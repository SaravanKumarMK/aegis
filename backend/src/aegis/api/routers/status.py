"""GET /api/status and the session endpoints."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from aegis.api.deps import (
    OFFLINE_MESSAGE,
    SESSION_HEADER,
    ApiDeps,
    SessionBusy,
    end_and_reset,
    get_deps,
    seconds_left,
    sweep_expired,
    sweep_stale,
    token_hash,
)
from aegis.contracts.testbed import AgentState, TestbedInfo
from aegis.core.errors import AegisError, AuthenticationError
from aegis.core.ids import SESSION, new_id
from aegis.domain import ACTIVE_WORK, RunStatus, strip_for_phase, strip_for_run

router = APIRouter(prefix="/api")

SUMMARIES = {
    "voting": "A small voting app: vote for cats or dogs and watch the result change live.",
    "boutique": "An online shop: browse products, fill a cart and check out.",
}


def _testbed_view(deps: ApiDeps, state: AgentState) -> dict[str, Any]:
    return {
        "active": state.active,
        "phase": state.phase.value,
        "progress": [p.model_dump() for p in state.progress],
        "services": [s.model_dump() for s in state.services],
        "app_url": deps.app_url(state.app_path),
        "results_url": deps.app_url(state.results_path) if state.results_path else None,
    }


def _catalog(items: list[TestbedInfo]) -> list[dict[str, Any]]:
    return [
        {"id": t.id, "name": t.name, "summary": SUMMARIES.get(t.id, ""),
         "services": [s.model_dump() for s in t.services],
         "approx_memory_mb": t.approx_memory_mb, "approx_start_s": t.approx_start_s}
        for t in items
    ]


@router.get("/status")
async def status(request: Request, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    await sweep_expired(deps)
    await sweep_stale(deps)
    online = await deps.testbed.health()
    state: AgentState | None = None
    catalog: list[dict[str, Any]] = []
    if online:
        try:
            state = await deps.testbed.state()
            catalog = _catalog(await deps.testbeds())
        except AegisError:
            online, state, catalog = False, None, []
            deps.testbed.forget_health()

    sess = await deps.repo.get_session()
    token = request.headers.get(SESSION_HEADER, "").strip()
    held = bool(sess.get("token_hash"))
    mine = held and bool(token) and token_hash(token) == sess["token_hash"]
    run = await deps.repo.get_run(sess["current_run_id"]) if sess.get("current_run_id") else None
    if mine and run is not None and RunStatus(run["status"]) in ACTIVE_WORK:
        # A visitor watching agents work is active even without clicking.
        now = deps.now()
        sess = await deps.repo.touch_session(sess["token_hash"], now, now - deps.idle) or sess

    if not online or state is None:
        strip = "idle"
    elif run is not None and run["status"] not in (RunStatus.CANCELLED, RunStatus.REJECTED):
        # After a rejection the app is restored, so the testbed phase is the truth.
        strip = strip_for_run(run["status"]).value
    else:
        strip = strip_for_phase(state.phase.value).value

    usage = await deps.repo.usage(deps.now().date())
    s = deps.settings
    return {
        "services_online": online,
        "offline_message": None if online else OFFLINE_MESSAGE,
        "llm_configured": s.llm_configured,
        "strip": strip,
        "testbeds": catalog,
        "testbed": _testbed_view(deps, state) if online and state is not None else None,
        "session": {"held": held, "mine": mine, "seconds_left": seconds_left(deps, sess)},
        "active_run_id": sess.get("current_run_id"),
        "caps": {
            "demos_left_today": max(0, s.daily_demo_cap - usage.get("demos", 0)),
            "model_calls_left_today": max(0, s.daily_model_call_cap - usage.get("model_calls", 0)),
        },
    }


@router.post("/session", status_code=201)
async def open_session(request: Request, deps: ApiDeps = Depends(get_deps)) -> Any:
    await sweep_expired(deps)
    now = deps.now()
    token = request.headers.get(SESSION_HEADER, "").strip()
    if token:
        sess = await deps.repo.touch_session(token_hash(token), now, now - deps.idle)
        if sess is not None:
            return {"token": token, "seconds_left": seconds_left(deps, sess)}
    token = secrets.token_urlsafe(32)
    if await deps.repo.acquire_session(token_hash(token), new_id(SESSION), now):
        return {"token": token, "seconds_left": deps.settings.session_idle_s}
    raise SessionBusy(seconds_left(deps, await deps.repo.get_session()))


@router.delete("/session", status_code=204)
async def close_session(request: Request, deps: ApiDeps = Depends(get_deps)) -> Response:
    token = request.headers.get(SESSION_HEADER, "").strip()
    if not token:
        raise AuthenticationError("Start a session first", code="NO_SESSION")
    sess = await deps.repo.get_session()
    if sess.get("token_hash") == token_hash(token):
        old = await deps.repo.end_session(sess["session_id"], require_reset=True)
        if old:
            await end_and_reset(deps, old, "The visitor ended the session")
    return Response(status_code=204)


def busy_response(exc: SessionBusy) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"error": {"code": exc.code, "message": exc.message},
                 "seconds_left": exc.seconds_left},
    )
