"""Review fixes: stale runs, owed resets, guarded dispatch, demo units, probe."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from aegis.api.deps import ApiDeps
from aegis.contracts.testbed import ProbeResult
from aegis.core.errors import SourceUnavailable
from aegis.persistence.repo import MSG_RUN_STOPPED
from api.conftest import Api, make_settings
from api.fakes import FakeRepo, FakeTestbed, probe


def _break(api: Api, headers: dict[str, str]) -> str:
    resp = api.client.post("/api/demo/break", headers=headers)
    assert resp.status_code == 202, resp.text
    return str(resp.json()["run_id"])


def test_status_poll_fails_a_run_whose_job_ended_without_ending_it(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    (job,) = api.repo.jobs.values()
    job["status"] = "failed"  # the runner died after its job row, before the run
    api.clock.advance(30)  # within the grace: a dispatch may still be landing
    api.client.get("/api/status")
    assert api.repo.runs[run_id]["status"] == "breaking"
    api.clock.advance(200)
    body = api.client.get("/api/status", headers=h).json()
    run = api.repo.runs[run_id]
    assert (run["status"], run["outcome"], run["error"]) == ("failed", "error", MSG_RUN_STOPPED)
    assert body["strip"] == "failed"
    assert api.repo.session["reset_required"] is True


def test_status_poll_fails_an_over_age_job_and_its_run(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    (job,) = api.repo.jobs.values()
    job.update(status="running", age_s=4000.0)
    api.client.get("/api/status")
    assert job["status"] == "failed"
    assert api.repo.runs[run_id]["status"] == "failed"


def test_a_lost_expiry_reset_is_owed_and_resent_by_start(api: Api) -> None:
    mine = api.session()
    _break(api, mine)
    api.clock.advance(901)
    api.dispatcher.fail = True  # the expiry's reset dispatch is lost
    assert api.client.get("/api/status").status_code == 200  # not a 500
    assert api.repo.session["reset_required"] is True
    api.dispatcher.fail = False
    h = api.session()
    resp = api.client.post("/api/demo/start", json={"testbed_id": "voting"}, headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESETTING"
    assert api.dispatcher.jobs[-1][0] == "reset"  # re-sent
    assert "start:voting" not in api.testbed.calls
    # The re-sent reset is now pending, so a second click does not send another.
    api.client.post("/api/demo/break", headers=h)
    assert [k for k, _ in api.dispatcher.jobs].count("reset") == 1


def test_an_owed_reset_refuses_inside_the_run_transaction(api: Api) -> None:
    h = api.session()
    # Owed after the route's pre-check (a concurrent reset request): the
    # session-locked check in create_run still refuses, and spends no unit.
    real = api.repo.has_pending_job

    async def owe_after_check(kind: str, max_age_s: float = 3600.0) -> bool:
        pending = await real(kind, max_age_s)
        api.repo.session["reset_required"] = True
        return pending

    api.repo.has_pending_job = owe_after_check  # type: ignore[method-assign]
    resp = api.client.post("/api/demo/break", headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESETTING"
    assert api.repo.runs == {}
    assert api.repo.usage_rows == {}


def test_a_failed_dispatch_of_any_kind_fails_the_run_and_refunds_the_demo(api: Api) -> None:
    async def explode(kind: str, payload: dict[str, Any]) -> str:
        raise RuntimeError("queue client bug")

    api.dispatcher.dispatch = explode  # type: ignore[method-assign]
    resp = api.client.post("/api/demo/break", headers=api.session())
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "DISPATCH_FAILED"
    (run,) = api.repo.runs.values()
    assert run["status"] == "failed" and run["outcome"] == "error"
    assert api.repo.events[-1]["kind"] == "error"
    assert api.client.get("/api/status").json()["caps"]["demos_left_today"] == 20


def test_a_failed_approve_event_still_ends_the_run(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    api.repo.runs[run_id]["status"] = "awaiting_approval"
    real = api.repo.add_event
    calls = 0

    async def flaky(run_id: str, **kw: Any) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("database blip")
        return await real(run_id, **kw)

    api.repo.add_event = flaky  # type: ignore[method-assign]
    resp = api.client.post(f"/api/runs/{run_id}/approve", headers=h)
    assert resp.status_code == 502
    assert api.repo.runs[run_id]["status"] == "failed"
    assert [k for k, _ in api.dispatcher.jobs] == ["investigate"]  # no apply


class SlowProbe(FakeTestbed):
    def __init__(self, fail: bool = False) -> None:
        super().__init__()
        self.n = 0
        self.fail = fail

    async def probe(self) -> ProbeResult:
        self.n += 1
        await asyncio.sleep(0.02)
        if self.fail:
            raise SourceUnavailable("agent down")
        return probe(True)


def _deps(tb: FakeTestbed) -> ApiDeps:
    return ApiDeps(settings=make_settings(), repo=FakeRepo(), testbed=tb,  # type: ignore[arg-type]
                   reveal=None, dispatcher=None)  # type: ignore[arg-type]


async def test_fresh_probe_is_single_flight() -> None:
    tb = SlowProbe()
    deps = _deps(tb)
    results = await asyncio.gather(*(deps.fresh_probe() for _ in range(5)))
    assert all(r.ok for r in results)
    assert tb.n == 1  # five concurrent visitors, one probe


async def test_fresh_probe_caches_a_failure_for_the_same_window() -> None:
    tb = SlowProbe(fail=True)
    deps = _deps(tb)
    outcomes = await asyncio.gather(*(deps.fresh_probe() for _ in range(4)),
                                    return_exceptions=True)
    assert all(isinstance(o, SourceUnavailable) for o in outcomes)
    with pytest.raises(SourceUnavailable):
        await deps.fresh_probe()
    assert tb.n == 1
