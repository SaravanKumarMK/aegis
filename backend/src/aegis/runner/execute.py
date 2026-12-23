"""Run one claimed job. Shared by the Cloud Run Job and the local runner."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any

from aegis.agents.orchestrator import Deps, run_job
from aegis.clients.testbed import TestbedClient
from aegis.core.config import Settings
from aegis.core.errors import AegisError, DomainError, NotFoundError, ValidationError
from aegis.core.logging import bind_incident_id, get_logger
from aegis.domain import RunStatus
from aegis.llm.base import LLM
from aegis.llm.factory import build_llm
from aegis.persistence import PgRunStore, Repo, create_pool, migrate

log = get_logger(__name__)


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


async def run_reset(payload: dict[str, Any], ctx: RunnerContext) -> None:
    """Stop the testbed, restore clean source, and end the session it belonged to."""
    session_id = payload.get("session_id")
    sess = await ctx.repo.get_session()
    same = bool(session_id) and sess.get("session_id") == session_id
    if same and sess.get("current_run_id"):
        with contextlib.suppress(DomainError):  # already terminal
            await ctx.store.set_status(sess["current_run_id"], RunStatus.CANCELLED,
                                       error="The demo was reset")
    await ctx.testbed.reset()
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


async def run_claimed(job: dict[str, Any], ctx: RunnerContext) -> bool:
    """Execute a claimed job and record the outcome. Never raises."""
    payload = job.get("payload") or {}
    run_id = payload.get("run_id")
    bind_incident_id(run_id)
    log.info("job started", job_id=job["id"], kind=job["kind"])
    try:
        await execute(job, ctx)
    except Exception as exc:  # noqa: BLE001 - every failure must be recorded
        message = exc.message if isinstance(exc, AegisError) else type(exc).__name__
        log.error("job failed", job_id=job["id"], kind=job["kind"], error=message)
        await ctx.repo.finish_job(job["id"], "failed", message)
        if run_id:
            # A run whose job died must not look as if agents are still working.
            with contextlib.suppress(DomainError, NotFoundError):
                await ctx.store.set_status(run_id, RunStatus.FAILED,
                                           error="The agents stopped unexpectedly")
        return False
    finally:
        bind_incident_id(None)
    await ctx.repo.finish_job(job["id"], "done")
    log.info("job done", job_id=job["id"], kind=job["kind"])
    return True
