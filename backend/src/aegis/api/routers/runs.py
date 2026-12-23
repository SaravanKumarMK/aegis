"""Read-only views of runs: list, detail, events, samples, report, analytics, logs, probe."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from aegis.api import views
from aegis.api.deps import ApiDeps, get_deps
from aegis.contracts.testbed import Samples
from aegis.core.errors import AegisError, DomainError, NotFoundError
from aegis.core.logging import get_logger
from aegis.domain import strip_for_run

log = get_logger(__name__)
router = APIRouter(prefix="/api")


async def _run(deps: ApiDeps, run_id: str) -> dict[str, Any]:
    run = await deps.repo.get_run(run_id)
    if run is None:
        raise NotFoundError("No such run")
    return run


@router.get("/runs")
async def list_runs(
    status: str | None = Query(None, max_length=32),
    testbed: str | None = Query(None, max_length=32),
    q: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=100),
    before: str | None = Query(None, max_length=64),
    deps: ApiDeps = Depends(get_deps),
) -> dict[str, Any]:
    rows = await deps.repo.list_runs(status=status, testbed=testbed, q=q, limit=limit,
                                     before=before)
    now = deps.now()
    return {"runs": [views.run_summary(r, now) for r in rows],
            "next_before": rows[-1]["id"] if len(rows) == limit else None}


async def _detail(deps: ApiDeps, run: dict[str, Any]) -> dict[str, Any]:
    marks = views.stage_marks(await deps.repo.list_events(run["id"], kind="stage"))
    return views.run_detail(run, deps.now(), deps.app_url(), marks)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    return await _detail(deps, await _run(deps, run_id))


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, after: int = Query(0, ge=0),
                     deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    run = await _run(deps, run_id)
    rows = await deps.repo.list_events(run_id, after=after)
    return {"events": [views.event(r) for r in rows], "status": run["status"],
            "strip": strip_for_run(run["status"]).value}


@router.get("/runs/{run_id}/samples")
async def run_samples(run_id: str, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    run = await _run(deps, run_id)
    if not views.is_terminal(run["status"]) and await deps.testbed.health():
        # Record what the laptop prober saw since the last stored sample, so the
        # chart is live while the run is, and permanent afterwards.
        stored = await deps.repo.list_samples(run_id)
        since = stored[-1]["at"] if stored else run["created_at"].timestamp() - 60
        try:
            fresh: Samples = await deps.testbed.samples(since=since)
            await deps.repo.add_samples(run_id, [s.model_dump() for s in fresh.samples
                                                 if s.at > since])
        except AegisError as exc:
            log.warning("samples unavailable", run_id=run_id, error=exc.message)
    rows = await deps.repo.list_samples(run_id)
    return {"samples": [{"at": r["at"], "ok": r["ok"], "latency_ms": r["latency_ms"],
                         "failed": r["failed"]} for r in rows],
            "markers": views.markers(run)}


@router.get("/runs/{run_id}/report")
async def run_report(run_id: str, deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    run = await _run(deps, run_id)
    reveal = None
    # The terminal check comes first: a live run's break is never fetched.
    if views.is_terminal(run["status"]):
        reveal = await deps.repo.get_reveal(run_id)
        if reveal is None:
            try:
                record = await deps.reveal.reveal(run_id)
                await deps.repo.save_reveal(run_id, record.model_dump())
                reveal = await deps.repo.get_reveal(run_id)
            except AegisError as exc:
                log.warning("reveal unavailable", run_id=run_id, error=exc.message)
    return {**(await _detail(deps, run)), **views.report_extras(run, reveal)}


@router.get("/analytics")
async def analytics(deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    return views.analytics(await deps.repo.analytics_rows(), deps.now())


@router.get("/events")
async def events(
    q: str | None = Query(None, max_length=200),
    agent: str | None = Query(None, max_length=32),
    kind: str | None = Query(None, max_length=32),
    run_id: str | None = Query(None, max_length=64),
    testbed: str | None = Query(None, max_length=32),
    status: str | None = Query(None, max_length=32),
    limit: int = Query(100, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
    deps: ApiDeps = Depends(get_deps),
) -> dict[str, Any]:
    rows = await deps.repo.search_events(q=q, agent=agent, kind=kind, run_id=run_id,
                                         testbed=testbed, status=status, limit=limit,
                                         before_id=before_id)
    return {"events": [views.event(r, with_id=True) for r in rows],
            "next_before_id": rows[-1]["id"] if len(rows) == limit else None}


@router.get("/testbed/probe")
async def testbed_probe(deps: ApiDeps = Depends(get_deps)) -> dict[str, Any]:
    state = await deps.testbed.state()
    if state.active is None or state.phase.value not in ("running", "broken", "patching"):
        raise DomainError("No app is running", code="NO_TESTBED")
    return (await deps.fresh_probe()).model_dump()
