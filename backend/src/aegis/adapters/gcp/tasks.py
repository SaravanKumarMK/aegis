"""Cloud Tasks dispatcher: each job becomes a task whose HTTP target runs the
Cloud Run Job with ``AEGIS_JOB_ID`` overridden. The task carries only the job
id; the payload stays in Postgres and no secret ever enters a task body."""

from __future__ import annotations

import base64
import json
from typing import Any, Protocol

import httpx

from aegis.core.errors import AuthenticationError, ExternalServiceError
from aegis.core.ids import JOB, new_id
from aegis.core.resilience import retry_async
from aegis.persistence.repo import Repo

SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class TokenSource(Protocol):
    async def token(self) -> str: ...


class GcpTasksDispatcher:
    def __init__(
        self,
        repo: Repo,
        *,
        project: str,
        region: str,
        queue: str,
        runner_job: str,
        service_account: str,
        tokens: TokenSource,
        client: httpx.AsyncClient,
    ) -> None:
        self._repo = repo
        self._parent = f"projects/{project}/locations/{region}/queues/{queue}"
        self._run_url = (
            f"https://run.googleapis.com/v2/projects/{project}/locations/{region}"
            f"/jobs/{runner_job}:run"
        )
        self._sa = service_account
        self._tokens = tokens
        self._client = client

    def task_for(self, job_id: str) -> dict[str, Any]:
        body = {"overrides": {"containerOverrides": [
            {"env": [{"name": "AEGIS_JOB_ID", "value": job_id}]}
        ]}}
        return {"task": {
            # Named after the job, so a retried create is deduplicated by Cloud Tasks.
            "name": f"{self._parent}/tasks/{job_id}",
            "httpRequest": {
                "url": self._run_url,
                "httpMethod": "POST",
                "headers": {"Content-Type": "application/json"},
                "body": base64.b64encode(json.dumps(body).encode()).decode(),
                "oauthToken": {"serviceAccountEmail": self._sa, "scope": SCOPE},
            },
        }}

    async def dispatch(self, kind: str, payload: dict[str, Any]) -> str:
        job_id = new_id(JOB)
        await self._repo.insert_job(job_id, kind, payload)
        url = f"https://cloudtasks.googleapis.com/v2/{self._parent}/tasks"
        task = self.task_for(job_id)

        async def create() -> None:
            token = await self._tokens.token()
            try:
                resp = await self._client.post(
                    url, json=task, headers={"Authorization": f"Bearer {token}"}, timeout=10.0
                )
            except httpx.TransportError as exc:
                raise ExternalServiceError(f"cloud tasks: {type(exc).__name__}") from exc
            if resp.status_code == 409:  # ALREADY_EXISTS: an earlier attempt landed
                return
            if resp.status_code >= 500 or resp.status_code == 429:
                raise ExternalServiceError(f"cloud tasks answered {resp.status_code}")
            if resp.status_code in (401, 403):
                raise AuthenticationError(f"cloud tasks refused: {resp.status_code}")
            if resp.status_code >= 400:
                raise ExternalServiceError(
                    f"cloud tasks rejected the task: {resp.status_code}", retryable=False
                )

        try:
            await retry_async(create, attempts=3, base_delay=0.5, what="cloud tasks create")
        except Exception as exc:
            # No sweeper in the cloud: a job that was never enqueued must not
            # look pending forever.
            await self._repo.finish_job(job_id, "failed", f"dispatch failed: {exc}")
            raise
        return job_id
