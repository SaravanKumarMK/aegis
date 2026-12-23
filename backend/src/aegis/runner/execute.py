"""Run one claimed job. Shared by the Cloud Run Job and the local runner."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aegis.agents.orchestrator import Deps, run_job
from aegis.clients.testbed import TestbedClient, transient
from aegis.core.config import Settings
from aegis.core.errors import AegisError, DomainError, ValidationError
from aegis.core.logging import bind_incident_id, get_logger
from aegis.domain import RunStatus
from aegis.llm.base import LLM
from aegis.llm.factory import build_llm
from aegis.persistence import PgRunStore, Repo, create_pool, migrate

log = get_logger(__name__)

# A reset that finds the testbed busy (another agent job still finishing) or
# unreachable is asked again, for at most this long, before the job fails and
# the reset stays owed.
RESET_RETRY_S = 600.0
RESET_PAUSE_S = 5.0


@dataclass
class RunnerContext:
    settings: Settings
    repo: Repo
    store: PgRunStore
    testbed: TestbedClient
    llm: LLM | None
    pool: Any = None

    async def aclose(self) -> None:
        await self.testbed.aclose()
        if self.pool is not None:
            await self.pool.close()


async def build_context(settings: Settings) -> RunnerContext:
    pool = await create_pool(settings.database_url.get_secret_value(),
                             statement_timeout_ms=settings.db_statement_timeout_ms)
    await migrate(pool)
    repo = Repo(pool)
    return RunnerContext(
        settings=settings,
        repo=repo,
        store=PgRunStore(repo, run_budget=settings.run_model_call_budget,
                         daily_cap=settings.daily_model_call_cap),
        testbed=TestbedClient(settings.testbed_agent_url, settings.keyring()),
        # Unwrapped on purpose: the orchestrator wraps it per run in
        # ``BudgetedLLM``, which calls ``count_model_call``. Wrapping here too
        # would count every call twice.
        llm=build_llm(settings),
        pool=pool,
    )


async def _reset_testbed(testbed: TestbedClient) -> None:
    end = time.monotonic() + RESET_RETRY_S
    while True:
        try:
            await testbed.reset()
            return
        except AegisError as exc:
            busy = exc.code == "TESTBED_CONFLICT"
            if not (busy or transient(exc)) or time.monotonic() >= end:
                raise
            log.warning("reset refused for now; asking again", code=exc.code)
        await asyncio.sleep(RESET_PAUSE_S)


async def run_reset(payload: dict[str, Any], ctx: RunnerContext) -> None:
    """Stop the testbed, restore clean source, and end the session it belonged to."""
    session_id = payload.get("session_id")
    sess = await ctx.repo.get_session()
    same = bool(session_id) and sess.get("session_id") == session_id
    if same and sess.get("current_run_id"):
        with contextlib.suppress(DomainError):  # already terminal
            await ctx.store.set_status(sess["current_run_id"], RunStatus.CANCELLED,
                                       error="The demo was reset")
    await _reset_testbed(ctx.testbed)
    await ctx.repo.clear_reset_required()
    if same and session_id:
        if payload.get("end_session", True):
            await ctx.repo.end_session(session_id)
        elif not payload.get("keep_run"):
            await ctx.repo.clear_current_run(session_id)


async def execute(job: dict[str, Any], ctx: RunnerContext) -> None:
    kind, payload = job["kind"], job.get("payload") or {}
    if kind == "reset":
        await run_reset(payload, ctx)
        return
    if kind not in ("investigate", "apply"):
        raise ValidationError(f"unknown job kind {kind!r}")
    deps = Deps(testbed=ctx.testbed, store=ctx.store, llm=ctx.llm,
                max_fix_attempts=ctx.settings.max_fix_attempts)
    await run_job(kind, payload, deps)


async def _record_failure(job: dict[str, Any], ctx: RunnerContext, run_id: str | None,
                          message: str, *, died: bool) -> None:
    """The run first, so a visitor never watches agents that are not there;
    each write separately, so one failing does not lose the other."""
    if run_id or died:
        try:
            await ctx.repo.fail_runs([run_id] if run_id else [], datetime.now(UTC),
                                     require_reset=died)
        except Exception as exc:  # noqa: BLE001 - the job row must still be written
            log.error("could not fail the run", job_id=job["id"], error_type=type(exc).__name__)
    try:
        await ctx.repo.finish_job(job["id"], "failed", message)
    except Exception as exc:  # noqa: BLE001 - the staleness sweep ends it later
        log.error("could not fail the job", job_id=job["id"], error_type=type(exc).__name__)


async def run_claimed(job: dict[str, Any], ctx: RunnerContext) -> bool:
    """Execute a claimed job and record the outcome. Never raises, except to
    pass on a cancellation after recording it."""
    payload = job.get("payload") or {}
    run_id = payload.get("run_id")
    bind_incident_id(run_id)
    log.info("job started", job_id=job["id"], kind=job["kind"])
    try:
        await execute(job, ctx)
    except Exception as exc:  # noqa: BLE001 - every failure must be recorded
        message = exc.message if isinstance(exc, AegisError) else type(exc).__name__
        log.error("job failed", job_id=job["id"], kind=job["kind"], error=message)
        await _record_failure(job, ctx, run_id, message, died=False)
        return False
    except BaseException:
        # Cancelled (SIGTERM, shutdown) part-way: the testbed may be half-changed.
        log.error("job cancelled", job_id=job["id"], kind=job["kind"])
        await _record_failure(job, ctx, run_id, "cancelled", died=True)
        raise
    finally:
        bind_incident_id(None)
    await ctx.repo.finish_job(job["id"], "done")
    log.info("job done", job_id=job["id"], kind=job["kind"])
    return True
