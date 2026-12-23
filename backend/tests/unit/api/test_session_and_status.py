from __future__ import annotations

import pytest

from aegis.api.deps import OFFLINE_MESSAGE
from api.conftest import Api

MUTATIONS = [
    ("post", "/api/demo/start", {"testbed_id": "voting"}),
    ("post", "/api/demo/break", None),
    ("post", "/api/demo/reset", None),
    ("post", "/api/runs/run_x/approve", None),
    ("post", "/api/runs/run_x/reject", None),
    ("delete", "/api/session", None),
]


def test_status_online_has_the_documented_shape(api: Api) -> None:
    body = api.client.get("/api/status").json()
    assert set(body) == {"services_online", "offline_message", "llm_configured", "strip",
                         "testbeds", "testbed", "session", "active_run_id", "caps"}
    assert body["services_online"] is True and body["offline_message"] is None
    assert body["strip"] == "healthy"
    assert body["testbed"]["app_url"] == "http://localhost:8090/app/"
    assert body["testbed"]["results_url"] == "http://localhost:8090/results/"
    assert set(body["testbeds"][0]) == {"id", "name", "summary", "services",
                                        "approx_memory_mb", "approx_start_s"}
    assert body["session"] == {"held": False, "mine": False, "seconds_left": 0}
    assert body["caps"] == {"demos_left_today": 20, "model_calls_left_today": 400}


def test_status_offline_shows_the_exact_message(api: Api) -> None:
    api.testbed.online = False
    body = api.client.get("/api/status").json()
    assert body["services_online"] is False
    assert body["offline_message"] == (
        "Aegis works only while its demo services are turned on. They are off right now.")
    assert body["offline_message"] == OFFLINE_MESSAGE
    assert body["testbed"] is None and body["strip"] == "idle"


@pytest.mark.parametrize(("method", "path", "body"), MUTATIONS)
def test_mutations_without_a_session_token_are_rejected(
    api: Api, method: str, path: str, body: dict[str, str] | None
) -> None:
    resp = api.client.request(method.upper(), path, json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "NO_SESSION"
    assert api.dispatcher.jobs == []
    assert "start:voting" not in api.testbed.calls


def test_a_second_session_gets_409_with_seconds_left(api: Api) -> None:
    mine = api.session()
    api.clock.advance(100)
    resp = api.client.post("/api/session")
    assert resp.status_code == 409
    assert resp.json() == {"error": {"code": "BUSY", "message": "Someone is running a demo"},
                           "seconds_left": 800}
    # The holder's own token refreshes rather than conflicts.
    again = api.client.post("/api/session", headers=mine)
    assert again.status_code == 201 and again.json()["token"] == mine["X-Aegis-Session"]


def test_a_stranger_token_cannot_act_while_someone_holds(api: Api) -> None:
    api.session()
    resp = api.client.post("/api/demo/break", headers={"X-Aegis-Session": "forged"})
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "SESSION_EXPIRED"
    assert api.repo.runs == {} and api.dispatcher.jobs == []


def test_status_reports_mine_from_the_header(api: Api) -> None:
    mine = api.session()
    assert api.client.get("/api/status", headers=mine).json()["session"]["mine"] is True
    other = api.client.get("/api/status").json()["session"]
    assert other["held"] is True and other["mine"] is False and other["seconds_left"] == 900


def test_idle_session_expires_lazily_and_dispatches_a_reset(api: Api) -> None:
    mine = api.session()
    run_id = api.client.post("/api/demo/break", headers=mine).json()["run_id"]
    api.repo.runs[run_id]["status"] = "awaiting_approval"  # waiting on a human
    api.clock.advance(901)
    new = api.client.post("/api/session")
    assert new.status_code == 201
    assert api.repo.runs[run_id]["status"] == "cancelled"
    assert ("reset", {"session_id": api.repo.runs[run_id]["session_id"],
                      "end_session": True}) in api.dispatcher.jobs
    # The old token is dead, and says so, so the UI drops it.
    resp = api.client.post("/api/demo/reset", headers=mine)
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "SESSION_EXPIRED"


def test_expired_token_with_nobody_holding_says_so(api: Api) -> None:
    mine = api.session()
    api.clock.advance(901)
    resp = api.client.post("/api/demo/reset", headers=mine)
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "SESSION_EXPIRED"


def test_watching_an_active_run_keeps_the_session_alive(api: Api) -> None:
    mine = api.session()
    api.client.post("/api/demo/break", headers=mine)
    for _ in range(3):
        api.clock.advance(600)
        assert api.client.get("/api/status", headers=mine).json()["session"]["mine"] is True


def test_delete_session_resets_the_testbed(api: Api) -> None:
    mine = api.session()
    assert api.client.delete("/api/session", headers=mine).status_code == 204
    assert api.dispatcher.jobs[-1][0] == "reset"
    assert api.client.post("/api/session").status_code == 201
