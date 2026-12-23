"""Fixed visitor actions. Each needs the session holder's token; nothing a
visitor sends reaches an agent, a shell or Docker except a known action name."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from aegis.api.deps import (
    ApiDeps,
    cancel_run,
    get_deps,
    refuse_while_resetting,
    request_reset,
    require_session,
)
from aegis.core.errors import (
    AegisError,
    AuthorizationError,
    DomainError,
    ExternalServiceError,
    NotFoundError,
)
from aegis.core.ids import RUN, new_id
from aegis.core.logging import get_logger
from aegis.domain import TERMINAL, RunStatus

log = get_logger(__name__)
router = APIRouter(prefix="/api")

MSG_NOT_STARTED = "The agents could not be started"


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    testbed_id: Literal["voting", "boutique"]


async def _dispatch_or_fail(deps: ApiDeps, run_id: str, kind: str, payload: dict[str, Any],
                            event: dict[str, Any] | None = None) -> None:
    """Narrate (optionally) and dispatch; on any failure end the run honestly
    instead of leaving it looking as if agents are working on it."""
    try:
        if event is not None:
            await deps.repo.add_event(run_id, **event)
        await deps.dispatcher.dispatch(kind, payload)
    except Exception as exc:
        log.error("dispatch failed", run_id=run_id, kind=kind, error_type=type(exc).__name__)
        try:
            await deps.repo.transition(run_id, RunStatus.FAILED, deps.now(), outcome="error",
                                       error=MSG_NOT_STARTED)
            await deps.repo.add_event(run_id, agent="system", kind="error",
                                      title="The run stopped", message=MSG_NOT_STARTED,
                                      detail={"outcome": "error"})
        except Exception as inner:  # noqa: BLE001 - the staleness sweep ends it later
            log.error("could not fail the run", run_id=run_id,
                      error_type=type(inner).__name__)
        if isinstance(exc, AegisError):
            raise
        raise ExternalServiceError(MSG_NOT_STARTED, code="DISPATCH_FAILED",
                                   retryable=False) from exc


@router.post("/demo/start", status_code=202)
async def start(body: StartBody, request: Request, deps: ApiDeps = Depends(get_deps)
                ) -> dict[str, Any]:
    sess = await require_session(deps, request)
    await refuse_while_resetting(deps, sess)
    # Re-checks the reset under the session lock, so the check is atomic.
    await deps.repo.set_session_testbed(sess["session_id"], body.testbed_id)
    await deps.testbed.start_testbed(body.testbed_id)
    return {"ok": True}


@router.post("/demo/break", status_code=202)
async def break_it(request: Request, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    sess = await require_session(deps, request)
    if sess.get("current_run_id"):
        current = await deps.repo.get_run(sess["current_run_id"])
        if current and RunStatus(current["status"]) not in TERMINAL:
            raise DomainError("a run is already in progress", code="RUN_ACTIVE")
    # A pending or owed reset would tear the testbed down under the new run.
    await refuse_while_resetting(deps, sess)
    state = await deps.testbed.state()
    if state.active is None or state.phase.value != "running":
        raise DomainError("Start the app and wait until it is running", code="NOT_RUNNING")
    run_id = new_id(RUN)
    now = deps.now()
    # One transaction: session, active run, owed reset and the day's demo unit.
    await deps.repo.create_run(sess["session_id"], run_id, state.active, now,
                               demo_cap=deps.settings.daily_demo_cap)
    try:
        await _dispatch_or_fail(deps, run_id, "investigate",
                                {"run_id": run_id, "attempt": 1, "learnings": []})
    except AegisError:
        await deps.repo.give_back_daily("demos", now.date())  # no demo ran
        raise
    return {"run_id": run_id}


@router.post("/demo/reset", status_code=202)
async def reset(request: Request, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    sess = await require_session(deps, request)
    await cancel_run(deps, sess.get("current_run_id"), "The visitor reset the demo")
    await deps.repo.clear_current_run(sess["session_id"])
    await request_reset(deps, {"session_id": sess["session_id"], "end_session": False})
    return {"ok": True}


async def _own_run(deps: ApiDeps, sess: dict[str, Any], run_id: str) -> dict[str, Any]:
    run = await deps.repo.get_run(run_id)
    if run is None:
        raise NotFoundError("No such run")
    if run.get("session_id") != sess["session_id"]:
        raise AuthorizationError("This run belongs to another session", code="NOT_YOUR_RUN")
    return run


@router.post("/runs/{run_id}/approve", status_code=202)
async def approve(run_id: str, request: Request, deps: ApiDeps = Depends(get_deps)
                  ) -> dict[str, Any]:
    sess = await require_session(deps, request)
    await _own_run(deps, sess, run_id)
    # The guarded move to ``applying`` is what makes a double click dispatch once.
    await deps.repo.transition(run_id, RunStatus.APPLYING, deps.now(),
                               expect=frozenset({RunStatus.AWAITING_APPROVAL.value}))
    await _dispatch_or_fail(deps, run_id, "apply", {"run_id": run_id}, event={
        "agent": "approve", "kind": "step", "title": "Fix approved",
        "message": "You approved the fix. It is being applied to the live app."})
    return {"ok": True}


@router.post("/runs/{run_id}/reject", status_code=202)
async def reject(run_id: str, request: Request, deps: ApiDeps = Depends(get_deps)
                 ) -> dict[str, Any]:
    sess = await require_session(deps, request)
    await _own_run(deps, sess, run_id)
    await deps.repo.transition(run_id, RunStatus.REJECTED, deps.now(), outcome="rejected",
                               expect=frozenset({RunStatus.AWAITING_APPROVAL.value}))
    await deps.repo.add_event(run_id, agent="approve", kind="result", title="Fix rejected",
                              message="You rejected the fix. The app is being reset to clean "
                                      "source so it works again.")
    # The orchestrator closes runs it ends; a rejection ends here, so close it
    # here (unlocks "What we broke"), then put the app back to clean source.
    try:
        await deps.testbed.close_run(run_id)
    except AegisError as exc:
        log.warning("close after reject failed; the report retries it", run_id=run_id,
                    error=exc.message)
    # ``active_run_id`` keeps pointing at the rejected run so its report stays
    # one click away; the restore job leaves it in place.
    await request_reset(deps, {"session_id": sess["session_id"], "end_session": False,
                               "keep_run": True})
    return {"ok": True}
