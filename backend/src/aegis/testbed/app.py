"""HTTP surface of the testbed agent (docs/rebuild/DESIGN.md section 4).

Every request except ``GET /health`` must carry a valid signature. The
middleware reads the body once, verifies it before any routing happens, then
replays the same bytes to the application, so what was verified is exactly
what the handler parses.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import metadata
from typing import Annotated, Any

from fastapi import FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aegis.contracts.testbed import (
    AgentJob,
    AgentState,
    BreakRequest,
    Health,
    JobRef,
    Logs,
    Metrics,
    PatchRequest,
    ProbeResult,
    Reveal,
    RollbackRequest,
    Samples,
    SearchRequest,
    SearchResult,
    SourceFile,
    SourceTree,
    TestbedInfo,
)
from aegis.core.errors import AegisError, AuthenticationError
from aegis.core.signing import Verifier
from aegis.testbed.service import TestbedAgent

MAX_BODY_BYTES = 1_048_576
RunId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]


def version() -> str:
    try:
        return metadata.version("aegis")
    except metadata.PackageNotFoundError:
        return "dev"


async def _reply(send: Send, status: int, body: dict[str, Any]) -> None:
    payload = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})


class SignatureMiddleware:
    def __init__(self, app: ASGIApp, verifier: Verifier, max_body: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.verifier = verifier
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method == "GET" and scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body:
                await _reply(send, 413, {"error": "BODY_TOO_LARGE"})
                return
            chunks.append(chunk)
            more = message.get("more_body", False)
        body = b"".join(chunks)
        target = (scope.get("raw_path") or scope["path"].encode()).decode("latin-1")
        if scope.get("query_string"):
            target += "?" + scope["query_string"].decode("latin-1")
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        try:
            self.verifier.verify(method, target, headers, body)
        except AuthenticationError as exc:
            await _reply(send, 401, {"error": exc.code})
            return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


def create_app(agent: TestbedAgent, verifier: Verifier) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await agent.startup()
        yield
        await agent.shutdown()

    app = FastAPI(title="aegis testbed agent", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)

    @app.exception_handler(AegisError)
    async def _aegis_error(_: Request, exc: AegisError) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": exc.message},
                            status_code=exc.http_status)

    def accepted(job_id: str) -> JSONResponse:
        return JSONResponse(JobRef(job_id=job_id).model_dump(), status_code=202)

    @app.get("/health")
    async def health() -> Health:
        return Health(ok=True, version=version())

    @app.get("/v1/testbeds")
    async def testbeds() -> list[TestbedInfo]:
        return agent.testbeds()

    @app.get("/v1/state")
    async def state() -> AgentState:
        return await agent.state()

    @app.post("/v1/testbeds/{testbed_id}/start", status_code=202)
    async def start(testbed_id: Annotated[str, Path(max_length=32)]) -> JSONResponse:
        return accepted(agent.start(testbed_id))

    @app.post("/v1/testbeds/{testbed_id}/stop", status_code=202)
    async def stop(testbed_id: Annotated[str, Path(max_length=32)]) -> JSONResponse:
        return accepted(agent.stop(testbed_id))

    @app.post("/v1/reset", status_code=202)
    async def reset() -> JSONResponse:
        return accepted(agent.reset())

    @app.post("/v1/break", status_code=202)
    async def break_(req: BreakRequest) -> JSONResponse:
        return accepted(agent.break_(req))

    @app.post("/v1/runs/{run_id}/close")
    async def close(run_id: RunId) -> dict[str, bool]:
        return agent.close(run_id)

    @app.get("/v1/runs/{run_id}/reveal")
    async def reveal(run_id: RunId) -> Reveal:
        return agent.reveal(run_id)

    @app.post("/v1/probe")
    async def probe() -> ProbeResult:
        return await agent.probe()

    @app.get("/v1/samples")
    async def samples(since: Annotated[float, Query()] = 0.0) -> Samples:
        return Samples(samples=agent.prober.since(since))

    @app.get("/v1/logs")
    async def logs(service: Annotated[str, Query(max_length=64)],
                   tail: Annotated[int, Query(ge=1, le=400)] = 200) -> Logs:
        return await agent.logs(service, tail)

    @app.get("/v1/metrics")
    async def metrics() -> Metrics:
        return await agent.metrics()

    @app.get("/v1/source/tree")
    async def tree(service: Annotated[str | None, Query(max_length=64)] = None) -> SourceTree:
        return agent.tree(service)

    @app.get("/v1/source/file")
    async def file(path: Annotated[str, Query(max_length=300)],
                   start: Annotated[int, Query(ge=1)] = 1,
                   end: Annotated[int | None, Query(ge=1)] = None) -> SourceFile:
        return agent.file(path, start, end)

    @app.post("/v1/source/search")
    async def search(req: SearchRequest) -> SearchResult:
        return agent.search(req)

    @app.post("/v1/patch/test", status_code=202)
    async def patch_test(req: PatchRequest) -> JSONResponse:
        return accepted(agent.patch_test(req))

    @app.post("/v1/patch/apply", status_code=202)
    async def patch_apply(req: PatchRequest) -> JSONResponse:
        return accepted(agent.patch_apply(req))

    @app.post("/v1/patch/rollback", status_code=202)
    async def rollback(req: RollbackRequest) -> JSONResponse:
        return accepted(agent.rollback(req))

    @app.get("/v1/jobs/{job_id}")
    async def job(job_id: Annotated[str, Path(max_length=64)]) -> AgentJob:
        return agent.jobs.get(job_id)

    # Starlette puts user middleware outside the router, so this runs first.
    app.add_middleware(SignatureMiddleware, verifier=verifier)
    return app
