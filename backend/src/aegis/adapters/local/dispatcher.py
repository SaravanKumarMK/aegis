"""Local stand-in for Cloud Tasks + Cloud Run Jobs: a ``jobs`` row plus a signed
POST to the runner. If the POST fails the row stays ``queued`` and the runner's
sweep picks it up, so a dispatch is never lost."""

from __future__ import annotations

from typing import Any

import httpx

from aegis.core.errors import AegisError
from aegis.core.ids import JOB, new_id
from aegis.core.logging import get_logger
from aegis.core.resilience import retry_async
from aegis.core.signing import Keyring, sign
from aegis.persistence.repo import Repo

log = get_logger(__name__)


class LocalDispatcher:
    def __init__(
        self,
        repo: Repo,
        runner_url: str,
        keyring: Keyring,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._repo = repo
        self._url = runner_url.rstrip("/")
        self._keyring = keyring
        self._client = httpx.AsyncClient(timeout=5.0, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def dispatch(self, kind: str, payload: dict[str, Any]) -> str:
        job_id = new_id(JOB)
        await self._repo.insert_job(job_id, kind, payload)
        path = f"/jobs/{job_id}"

        async def post() -> None:
            # Re-signed on every attempt: each nonce is single use. Retrying is
            # safe because the runner claims a job only while it is queued.
            headers = sign(self._keyring, "POST", path, b"")
            try:
                resp = await self._client.post(self._url + path, content=b"", headers=headers)
            except httpx.TransportError as exc:
                raise ConnectionError(str(exc)) from exc
            if resp.status_code >= 500:
                raise ConnectionError(f"runner answered {resp.status_code}")
            resp.raise_for_status()

        try:
            await retry_async(post, attempts=3, base_delay=0.2, what="runner dispatch")
        except (AegisError, OSError, httpx.HTTPError) as exc:
            log.warning("runner did not accept the job; left queued for its sweep",
                        job_id=job_id, kind=kind, error=str(exc))
        return job_id
