"""Signed async client for the testbed agent (implements ``agents.ports.TestbedAPI``).

The signed path is the agent-local path (``/v1/...?query``): when the base URL
carries a proxy prefix such as ``/agent``, that prefix is stripped by the proxy
before the agent verifies, so it is excluded here too.

Reads are retried with jitter (idempotent). Starting a job is a POST and is
never retried: a lost response might mean the job is already running.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from aegis.contracts.testbed import (
    AgentJob,
    AgentState,
    Edit,
    JobRef,
    JobStatus,
    Logs,
    Metrics,
    PatchApplyResult,
    PatchRequest,
    PatchTestResult,
    ProbeResult,
    RollbackResult,
    Samples,
    SearchResult,
    SourceFile,
    SourceTree,
    TestbedInfo,
)
from aegis.core.errors import (
    AegisError,
    AuthenticationError,
    DomainError,
    ExternalServiceError,
    NotFoundError,
    SourceUnavailable,
    TimeoutExceeded,
    ValidationError,
)
from aegis.core.resilience import retry_async
from aegis.core.signing import Keyring, sign

M = TypeVar("M", bound=BaseModel)

# Bounded waits for long agent jobs. Builds dominate; a break may build up to six times.
PROBE_TIMEOUT_S = 120.0
DEADLINES_S = {"break": 1500.0, "patch_test": 900.0, "patch_apply": 900.0,
               "rollback": 600.0, "reset": 300.0}
HEALTH_TTL_S = 20.0


class SignedHttp:
    def __init__(
        self,
        base_url: str,
        keyring: Keyring,
        *,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._prefix = httpx.URL(self._base).raw_path.rstrip(b"/")
        self._keyring = keyring
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            transport=transport,
            # ngrok free domains show an interstitial page unless this is sent.
            headers={"ngrok-skip-browser-warning": "1", "User-Agent": "aegis-control-plane"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        signed: bool = True,
        timeout_s: float | None = None,
    ) -> httpx.Response:
        content = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        req = self._client.build_request(
            method, self._base + path, params=clean or None, content=content,
            headers={"Content-Type": "application/json"} if body is not None else None,
            timeout=timeout_s if timeout_s is not None else httpx.USE_CLIENT_DEFAULT,
        )
        if signed:
            raw = req.url.raw_path
            local = raw[len(self._prefix):] if raw.startswith(self._prefix) else raw
            req.headers.update(sign(self._keyring, method, local.decode(), content))
        try:
            resp = await self._client.send(req)
        except httpx.TimeoutException as exc:
            raise TimeoutExceeded(f"testbed agent timed out on {path}") from exc
        except httpx.TransportError as exc:
            raise SourceUnavailable(f"testbed agent unreachable: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise _error_for(resp, path)
        return resp

    async def get_json(self, path: str, **kw: Any) -> Any:
        async def once() -> Any:
            return (await self.request("GET", path, **kw)).json()

        return await retry_async(once, attempts=3, base_delay=0.3, what=f"GET {path}")

    async def post_json(self, path: str, body: Any = None) -> Any:
        return (await self.request("POST", path, body=body)).json()


def _error_for(resp: httpx.Response, path: str) -> AegisError:
    detail = resp.text[:300]
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error") or data.get("detail") or detail
            detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
    except ValueError:
        pass
    ctx = {"path": path, "status": resp.status_code}
    status = resp.status_code
    if status in (401, 403):
        return AuthenticationError(f"testbed agent refused the signature: {detail}", context=ctx)
    if status == 404:
        return NotFoundError(detail or "not found", context=ctx)
    if status == 409:
        return DomainError(detail or "conflict", code="TESTBED_CONFLICT", context=ctx)
    if status in (400, 422):
        return ValidationError(detail or "rejected", context=ctx)
    return ExternalServiceError(f"testbed agent error {status}: {detail}", context=ctx,
                                retryable=status >= 500)


def transient(exc: AegisError) -> bool:
    """Unreachable, timed out or a 5xx: worth asking again; anything else is an answer."""
    if isinstance(exc, SourceUnavailable | TimeoutExceeded):
        return True
    return (isinstance(exc, ExternalServiceError) and exc.code == ExternalServiceError.code
            and int(exc.context.get("status", 0)) >= 500)


class TestbedClient:
    """The agents' view of the testbed, plus a few API-only calls (start, stop, health)."""

    __test__ = False  # not a pytest class

    def __init__(
        self,
        base_url: str,
        keyring: Keyring,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_interval_s: float = 1.0,
        deadlines: dict[str, float] | None = None,
    ) -> None:
        self.http = SignedHttp(base_url, keyring, transport=transport)
        self._poll = poll_interval_s
        self._deadlines = {**DEADLINES_S, **(deadlines or {})}
        self._health: tuple[float, bool] | None = None
        self._health_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------ helpers
    async def _get(self, model: type[M], path: str, /, **params: Any) -> M:
        return model.model_validate(await self.http.get_json(path, params=params))

    async def _job(self, kind: str, path: str, body: Any = None) -> dict[str, Any]:
        ref = JobRef.model_validate(await self.http.post_json(path, body))
        return await self.wait_job(ref.job_id, self._deadlines[kind])

    async def wait_job(self, job_id: str, deadline_s: float) -> dict[str, Any]:
        """Poll until the agent job ends. A blip while polling (tunnel drop,
        agent restart, 5xx) is not the job failing, so it is polled through
        until the job's own deadline."""
        end = time.monotonic() + deadline_s
        delay = self._poll
        while True:
            try:
                job: AgentJob | None = await self._get(AgentJob, f"/v1/jobs/{job_id}")
            except AegisError as exc:
                if not transient(exc):
                    raise
                job = None
            if job is not None and job.status is JobStatus.DONE:
                return job.result or {}
            if job is not None and job.status is JobStatus.FAILED:
                raise ExternalServiceError(
                    f"testbed job {job.kind} failed: {job.error or 'no detail'}",
                    code="TESTBED_JOB_FAILED", retryable=False,
                    context={"job_id": job_id, "kind": job.kind},
                )
            if time.monotonic() >= end:
                kind = job.kind if job is not None else "status"
                raise TimeoutExceeded(
                    f"testbed job {kind} did not finish in {deadline_s:.0f}s",
                    context={"job_id": job_id},
                )
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 5.0)

    # --------------------------------------------------------- API only
    async def health(self) -> bool:
        """Unsigned ``/health``; result cached 20 s, success or failure alike."""
        async with self._health_lock:
            now = time.monotonic()
            if self._health and now - self._health[0] < HEALTH_TTL_S:
                return self._health[1]
            try:
                resp = await self.http.request("GET", "/health", signed=False, timeout_s=5.0)
                ok = bool(resp.json().get("ok"))
            except (AegisError, ValueError):
                ok = False
            self._health = (now, ok)
            return ok

    def forget_health(self) -> None:
        self._health = None

    async def testbeds(self) -> list[TestbedInfo]:
        data = await self.http.get_json("/v1/testbeds")
        return [TestbedInfo.model_validate(t) for t in data]

    async def start_testbed(self, testbed_id: str) -> str:
        """Start without waiting; progress shows in ``state()``."""
        return JobRef.model_validate(
            await self.http.post_json(f"/v1/testbeds/{testbed_id}/start")
        ).job_id

    async def reset(self) -> dict[str, Any]:
        return await self._job("reset", "/v1/reset")

    # --------------------------------------------------- agents.ports.TestbedAPI
    async def state(self) -> AgentState:
        return await self._get(AgentState, "/v1/state")

    async def probe(self) -> ProbeResult:
        # The agent bounds a journey at 90 s; a broken app routinely takes 30 s
        # or more, so the default request timeout would end the run.
        resp = await self.http.request("POST", "/v1/probe", timeout_s=PROBE_TIMEOUT_S)
        return ProbeResult.model_validate(resp.json())

    async def samples(self, since: float = 0.0) -> Samples:
        return await self._get(Samples, "/v1/samples", since=since)

    async def logs(self, service: str, tail: int = 200) -> Logs:
        return await self._get(Logs, "/v1/logs", service=service, tail=tail)

    async def metrics(self) -> Metrics:
        return await self._get(Metrics, "/v1/metrics")

    async def tree(self, service: str | None = None) -> SourceTree:
        return await self._get(SourceTree, "/v1/source/tree", service=service)

    async def read_file(self, path: str, start: int = 1, end: int = 400) -> SourceFile:
        return await self._get(SourceFile, "/v1/source/file", path=path, start=start, end=end)

    async def search(self, pattern: str, service: str | None = None) -> SearchResult:
        return SearchResult.model_validate(
            await self.http.post_json("/v1/source/search", {"pattern": pattern, "service": service})
        )

    async def break_app(self, run_id: str, allow_llm: bool) -> dict[str, Any]:
        return await self._job("break", "/v1/break", {"run_id": run_id, "allow_llm": allow_llm})

    async def patch_test(self, run_id: str, edits: list[Edit]) -> PatchTestResult:
        body = PatchRequest(run_id=run_id, edits=edits).model_dump()
        return PatchTestResult.model_validate(await self._job("patch_test", "/v1/patch/test", body))

    async def patch_apply(self, run_id: str, edits: list[Edit]) -> PatchApplyResult:
        body = PatchRequest(run_id=run_id, edits=edits).model_dump()
        return PatchApplyResult.model_validate(
            await self._job("patch_apply", "/v1/patch/apply", body)
        )

    async def rollback(self, run_id: str) -> RollbackResult:
        return RollbackResult.model_validate(
            await self._job("rollback", "/v1/patch/rollback", {"run_id": run_id})
        )

    async def close_run(self, run_id: str) -> None:
        await self.http.post_json(f"/v1/runs/{run_id}/close")
