from __future__ import annotations

from aegis.contracts.testbed import Phase
from api.conftest import Api


def _break(api: Api, headers: dict[str, str]) -> str:
    resp = api.client.post("/api/demo/break", headers=headers)
    assert resp.status_code == 202, resp.text
    return str(resp.json()["run_id"])


def test_start_calls_the_agent_for_a_known_testbed_only(api: Api) -> None:
    h = api.session()
    assert api.client.post("/api/demo/start", json={"testbed_id": "voting"},
                           headers=h).status_code == 202
    assert "start:voting" in api.testbed.calls
    bad = api.client.post("/api/demo/start", json={"testbed_id": "../etc"}, headers=h)
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_FAILED"


def test_start_is_refused_while_a_reset_is_pending(api: Api) -> None:
    api.dispatcher.repo = api.repo
    h = api.session()
    api.client.post("/api/demo/reset", headers=h)
    resp = api.client.post("/api/demo/start", json={"testbed_id": "voting"}, headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESETTING"


def test_break_creates_one_run_and_dispatches_investigate(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    assert api.dispatcher.jobs == [("investigate", {"run_id": run_id, "attempt": 1,
                                                    "learnings": []})]
    again = api.client.post("/api/demo/break", headers=h)
    assert again.status_code == 409 and again.json()["error"]["code"] == "RUN_ACTIVE"
    assert api.client.get("/api/status", headers=h).json()["active_run_id"] == run_id


def test_break_needs_a_running_testbed(api: Api) -> None:
    api.testbed.phase = Phase.STARTING
    resp = api.client.post("/api/demo/break", headers=api.session())
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "NOT_RUNNING"


def test_daily_demo_cap_refuses_once_spent(api: Api) -> None:
    api.deps.settings.daily_demo_cap = 1
    h = api.session()
    run_id = _break(api, h)
    api.repo.runs[run_id]["status"] = "failed"
    resp = api.client.post("/api/demo/break", headers=h)
    assert resp.status_code == 429 and resp.json()["error"]["code"] == "CAP_REACHED"
    assert len(api.repo.runs) == 1
    status = api.client.get("/api/status").json()
    assert status["caps"]["demos_left_today"] == 0


def test_dispatch_failure_fails_the_run_honestly(api: Api) -> None:
    api.dispatcher.fail = True
    resp = api.client.post("/api/demo/break", headers=api.session())
    assert resp.status_code == 502
    (run,) = api.repo.runs.values()
    assert run["status"] == "failed"


def test_approve_only_from_awaiting_approval(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    api.repo.runs[run_id]["status"] = "investigating"
    early = api.client.post(f"/api/runs/{run_id}/approve", headers=h)
    assert early.status_code == 409 and early.json()["error"]["code"] == "WRONG_STATUS"
    assert [k for k, _ in api.dispatcher.jobs] == ["investigate"]

    api.repo.runs[run_id]["status"] = "awaiting_approval"
    assert api.client.post(f"/api/runs/{run_id}/approve", headers=h).status_code == 202
    assert api.repo.runs[run_id]["status"] == "applying"
    assert api.repo.runs[run_id]["approved_at"] is not None
    # A double click dispatches once.
    assert api.client.post(f"/api/runs/{run_id}/approve", headers=h).status_code == 409
    assert [k for k, _ in api.dispatcher.jobs] == ["investigate", "apply"]


def test_reject_only_from_awaiting_approval(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    assert api.client.post(f"/api/runs/{run_id}/reject", headers=h).status_code == 409
    api.repo.runs[run_id]["status"] = "awaiting_approval"
    assert api.client.post(f"/api/runs/{run_id}/reject", headers=h).status_code == 202
    run = api.client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "rejected" and run["strip"] == "broken"
    assert run["outcome"] == "rejected" and run["ended_at"] is not None
    # Rejecting closes the run at the agent and restores clean source.
    assert f"close:{run_id}" in api.testbed.calls
    assert api.dispatcher.jobs[-1] == ("reset", {"session_id": api.repo.runs[run_id]
                                                 ["session_id"], "end_session": False,
                                                 "keep_run": True})
    status = api.client.get("/api/status", headers=h).json()
    assert status["active_run_id"] == run_id  # the report stays one click away
    assert status["strip"] == "healthy"       # the app was restored; phase is the truth


def test_active_run_id_survives_a_terminal_run_until_reset(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    api.repo.runs[run_id]["status"] = "fixed"
    status = api.client.get("/api/status", headers=h).json()
    assert status["active_run_id"] == run_id and status["strip"] == "fixed"
    new_run = _break(api, h)  # "Break it again"
    assert api.client.get("/api/status").json()["active_run_id"] == new_run
    api.repo.runs[new_run]["status"] = "failed"
    resp = api.client.post("/api/demo/reset", headers=h)
    assert resp.status_code == 202, resp.text
    assert api.client.get("/api/status").json()["active_run_id"] is None


def test_report_hides_broken_until_terminal_and_never_calls_reveal_early(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    for status in ("breaking", "investigating", "awaiting_approval", "applying", "verifying"):
        api.repo.runs[run_id]["status"] = status
        body = api.client.get(f"/api/runs/{run_id}/report").json()
        assert body["broken"] is None and body["match"] is None
        assert body["hidden_reason"] == "The break stays hidden until the run ends"
    assert api.reveal.calls == []

    api.repo.runs[run_id]["status"] = "awaiting_approval"
    api.repo.runs[run_id]["diagnosis"] = {"service": "worker", "file": "worker/Program.cs",
                                          "root_cause": "comparison flipped"}
    api.client.post(f"/api/runs/{run_id}/reject", headers=h)
    body = api.client.get(f"/api/runs/{run_id}/report").json()
    assert body["broken"]["fault_type"] == "comparison_flip"
    assert body["match"] == {"service": True, "file": True}
    assert body["hidden_reason"] is None
    api.client.get(f"/api/runs/{run_id}/report")
    assert api.reveal.calls == [run_id]  # stored after the first read


def test_run_detail_events_and_samples_shapes(api: Api) -> None:
    h = api.session()
    run_id = _break(api, h)
    api.clock.advance(10)
    import asyncio

    asyncio.run(api.repo.transition(run_id, "broken", api.clock.now()))
    asyncio.run(api.repo.add_event(run_id, agent="detect", kind="step", title="Probing",
                                   message="Checking the vote page"))
    api.repo.runs[run_id]["patch"] = {"summary": "s", "diff": "d", "files": ["a.py"],
                                      "edits": [{"path": "a.py", "search": "x", "replace": "y"}]}
    detail = api.client.get(f"/api/runs/{run_id}").json()
    assert set(detail) >= {"id", "testbed_id", "status", "strip", "attempt", "outcome",
                           "created_at", "ended_at", "duration_s", "model_calls", "headline",
                           "stages", "diagnosis", "patch", "test_result", "verification",
                           "error", "app_url"}
    assert detail["stages"][0]["name"] == "break" and detail["stages"][0]["duration_s"] == 10.0
    assert detail["patch"] == {"summary": "s", "diff": "d", "files": ["a.py"]}  # no edits
    events = api.client.get(f"/api/runs/{run_id}/events?after=0").json()
    assert events["status"] == "broken" and events["events"][0]["seq"] == 1
    samples = api.client.get(f"/api/runs/{run_id}/samples").json()
    assert samples["samples"][0]["failed"] == ["Cast a vote"]
    assert samples["markers"][0]["label"] == "Broken"
    listed = api.client.get("/api/runs?limit=1").json()
    assert listed["runs"][0]["id"] == run_id and listed["next_before"] == run_id
    found = api.client.get("/api/events?q=vote").json()
    assert found["events"][0]["run_id"] == run_id
    assert api.client.get("/api/events?testbed=voting&status=broken").json()["events"]
    assert api.client.get("/api/events?testbed=boutique").json()["events"] == []


def test_stages_come_from_stage_events_across_attempts(api: Api) -> None:
    import asyncio

    h = api.session()
    run_id = _break(api, h)
    repo, clock = api.repo, api.clock

    def stage(name: str, after: float) -> None:
        clock.advance(after)
        repo.runs[run_id]["updated_at"] = clock.now()
        asyncio.run(repo.add_event(run_id, agent=name, kind="stage", title=name,
                                   message=f"{name} started.", detail={"stage": name}))

    stage("breaker", 1)
    stage("detect", 5)
    stage("investigate", 10)
    stage("apply", 20)
    stage("detect", 4)       # attempt 2 re-runs detect inside "investigating"
    stage("investigate", 6)
    clock.advance(30)
    asyncio.run(repo.transition(run_id, "failed", clock.now()))
    got = {s["name"]: s["duration_s"] for s in api.client.get(f"/api/runs/{run_id}").json()
           ["stages"]}
    assert got == {"break": 5.0, "detect": 16.0, "investigate": 50.0, "apply": 4.0}
    analytics = api.client.get("/api/analytics").json()["stage_durations"]
    assert {"stage": "detect", "mean_s": 16.0} in analytics


def test_analytics_counts_recorded_rows_only(api: Api) -> None:
    empty = api.client.get("/api/analytics").json()
    assert empty["totals"]["runs"] == 0 and empty["totals"]["fix_rate"] is None
    h = api.session()
    run_id = _break(api, h)
    api.repo.runs[run_id]["status"] = "awaiting_approval"
    api.client.post(f"/api/runs/{run_id}/reject", headers=h)
    body = api.client.get("/api/analytics").json()
    assert body["totals"]["runs"] == 1 and body["totals"]["rejected"] == 1
    assert body["by_testbed"] == [{"testbed_id": "voting", "runs": 1, "fixed": 0}]
    assert body["recent"][0]["id"] == run_id


def test_probe_needs_a_running_testbed_and_is_cached(api: Api) -> None:
    assert api.client.get("/api/testbed/probe").json()["ok"] is True
    api.client.get("/api/testbed/probe")
    assert api.testbed.calls.count("probe") == 1
    api.testbed.active = None
    assert api.client.get("/api/testbed/probe").status_code == 409


def test_rate_limit_answers_429(api: Api) -> None:
    api.deps.limiter.capacity = 2
    api.deps.limiter.refill = 0
    codes = [api.client.get("/api/runs").status_code for _ in range(4)]
    assert codes[-1] == 429


def test_cors_allows_the_configured_origin_only(api: Api) -> None:
    ok = api.client.get("/api/runs", headers={"Origin": "http://localhost:3000"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    bad = api.client.get("/api/runs", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_unknown_run_uses_the_error_envelope(api: Api) -> None:
    resp = api.client.get("/api/runs/run_missing")
    assert resp.status_code == 404
    assert resp.json() == {"error": {"code": "NOT_FOUND", "message": "No such run"}}


def test_break_is_refused_while_a_reset_is_pending(api: Api) -> None:
    # A queued reset would tear the testbed down under the new run.
    api.dispatcher.repo = api.repo
    h = api.session()
    api.client.post("/api/demo/reset", headers=h)
    resp = api.client.post("/api/demo/break", headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESETTING"
    assert not [j for j in api.dispatcher.jobs if j[0] == "investigate"]
