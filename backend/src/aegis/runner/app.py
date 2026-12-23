"""Local runner on :8001, standing in for Cloud Tasks + Cloud Run Jobs.

``POST /jobs/{id}`` must be signed; it only wakes the worker. The worker claims
queued rows oldest first, one at a time, so a lost POST is picked up by the
next sweep (every 30 s, and at boot).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from aegis.adapters import load_settings
from aegis.core.errors import AuthenticationError
from aegis.core.ids import JOB, is_id
from aegis.core.logging import configure_logging, get_logger
from aegis.core.signing import Verifier
from aegis.runner.execute import RunnerContext, build_context, run_claimed

log = get_logger(__name__)
SWEEP_S = 30.0


class Worker:
    def __init__(self, ctx: RunnerContext, sweep_s: float = SWEEP_S) -> None:
        self.ctx = ctx
        self.wake = asyncio.Event()
        self.sweep_s = sweep_s
        self.processed = 0

    async def run_pending(self) -> None:
        while (job := await self.ctx.repo.claim_next()) is not None:
            await run_claimed(job, self.ctx)
            self.processed += 1

    async def loop(self) -> None:
        cleaned = False
        while True:
            try:
                if not cleaned:
                    # Inside the guard: a database still waking at boot is
                    # retried on the next sweep rather than killing the worker.
                    stale = await self.ctx.repo.fail_stale_running()
                    cleaned = True
                    if stale:
                        log.warning("failed jobs left running by a previous runner",
                                    jobs=stale)
                await self.run_pending()
            except Exception as exc:  # noqa: BLE001 - the worker must outlive a DB blip
                log.error("sweep failed", error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), timeout=self.sweep_s)
            self.wake.clear()


def create_runner_app(ctx: RunnerContext | None = None, verifier: Verifier | None = None
                      ) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal ctx, verifier
        own = ctx is None
        if ctx is None:
            settings = await load_settings()
            settings.require("runner")
            configure_logging(settings.log_level)
            ctx = await build_context(settings)
        verifier = verifier or Verifier(ctx.settings.keyring())
        worker = Worker(ctx)
        app.state.worker = worker
        task = asyncio.create_task(worker.loop())
        app.state.worker_task = task
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if own:
                await ctx.aclose()

    app = FastAPI(title="Aegis runner", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.get("/health", response_model=None)
    async def health() -> Any:
        # A runner whose worker died accepts POSTs but runs nothing: unhealthy.
        task = getattr(app.state, "worker_task", None)
        if task is None or task.done():
            return JSONResponse(status_code=503, content={"ok": False})
        return {"ok": True}

    @app.post("/jobs/{job_id}", status_code=202, response_model=None)
    async def accept(job_id: str, request: Request) -> Any:
        body = await request.body()
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        assert verifier is not None
        try:
            verifier.verify("POST", path, dict(request.headers), body)
        except AuthenticationError as exc:
            return JSONResponse(status_code=401,
                                content={"error": {"code": exc.code, "message": exc.message}})
        if not is_id(job_id, JOB):
            return JSONResponse(status_code=422,
                                content={"error": {"code": "BAD_JOB_ID", "message": "bad id"}})
        app.state.worker.wake.set()
        return {"accepted": True}

    return app


def app() -> FastAPI:
    """Factory for ``uvicorn --factory aegis.runner.app:app``."""
    return create_runner_app()
