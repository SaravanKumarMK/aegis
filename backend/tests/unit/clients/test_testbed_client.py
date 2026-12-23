from __future__ import annotations

import inspect

import httpx
import pytest
import respx

from aegis.agents.ports import TestbedAPI as Port
from aegis.clients.reveal import RevealClient
from aegis.clients.testbed import TestbedClient
from aegis.contracts.testbed import Edit
from aegis.core.errors import ExternalServiceError, SourceUnavailable, TimeoutExceeded
from aegis.core.signing import Keyring, Verifier

KR = Keyring.parse("k1:" + "s" * 40)
BASE = "https://demo.ngrok.app/agent"
STATE = {"active": "voting", "phase": "running"}


def _verify(request: httpx.Request) -> None:
    """Check the request the way the agent will, after the proxy strips /agent."""
    raw = request.url.raw_path.decode()
    assert raw.startswith("/agent/")
    Verifier(KR).verify(request.method, raw[len("/agent"):], dict(request.headers),
                        request.content)


def client(**kw: object) -> TestbedClient:
    return TestbedClient(BASE, KR, poll_interval_s=0.01, **kw)  # type: ignore[arg-type]


def test_client_implements_the_agents_port_and_cannot_reveal() -> None:
    for name, _ in inspect.getmembers(Port, inspect.isfunction):
        assert hasattr(TestbedClient, name), name
    assert not hasattr(TestbedClient, "reveal")
    assert not any("reveal" in n for n in dir(TestbedClient))


@respx.mock
async def test_reads_are_signed_with_the_agent_local_path_and_query() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        _verify(request)
        assert request.headers["ngrok-skip-browser-warning"] == "1"
        assert request.url.params["service"] == "vote worker"
        return httpx.Response(200, json={"service": "vote worker", "lines": ["x"]})

    respx.get(f"{BASE}/v1/logs").mock(side_effect=handler)
    logs = await client().logs("vote worker", tail=50)
    assert logs.lines == ["x"]


@respx.mock
async def test_reads_retry_on_5xx_but_job_starts_do_not() -> None:
    route = respx.get(f"{BASE}/v1/state").mock(side_effect=[
        httpx.Response(503), httpx.Response(200, json=STATE)])
    assert (await client().state()).active == "voting"
    assert route.call_count == 2

    post = respx.post(f"{BASE}/v1/break").mock(return_value=httpx.Response(503))
    with pytest.raises(ExternalServiceError):
        await client().break_app("run_1", allow_llm=True)
    assert post.call_count == 1


@respx.mock
async def test_long_operations_poll_until_done() -> None:
    def start(request: httpx.Request) -> httpx.Response:
        _verify(request)
        assert request.content == b'{"run_id":"run_1","allow_llm":false}'
        return httpx.Response(202, json={"job_id": "ajb_1"})

    respx.post(f"{BASE}/v1/break").mock(side_effect=start)
    respx.get(f"{BASE}/v1/jobs/ajb_1").mock(side_effect=[
        httpx.Response(200, json={"job_id": "ajb_1", "kind": "break", "status": "running"}),
        httpx.Response(200, json={"job_id": "ajb_1", "kind": "break", "status": "done",
                                  "result": {"broken": True, "attempts": 2}}),
    ])
    assert await client().break_app("run_1", allow_llm=False) == {"broken": True, "attempts": 2}


@respx.mock
async def test_failed_and_overdue_jobs_raise() -> None:
    respx.post(f"{BASE}/v1/patch/test").mock(return_value=httpx.Response(202, json={"job_id": "j"}))
    respx.get(f"{BASE}/v1/jobs/j").mock(return_value=httpx.Response(
        200, json={"job_id": "j", "kind": "patch_test", "status": "failed", "error": "boom"}))
    with pytest.raises(ExternalServiceError) as info:
        await client().patch_test("run_1", [Edit(path="a.py", search="x", replace="y")])
    assert info.value.code == "TESTBED_JOB_FAILED"

    respx.get(f"{BASE}/v1/jobs/j").mock(return_value=httpx.Response(
        200, json={"job_id": "j", "kind": "patch_test", "status": "running"}))
    with pytest.raises(TimeoutExceeded):
        await client(deadlines={"patch_test": 0.05}).patch_test(
            "run_1", [Edit(path="a.py", search="x", replace="y")])


@respx.mock
async def test_health_is_unsigned_and_cached() -> None:
    route = respx.get(f"{BASE}/health").mock(
        return_value=httpx.Response(200, json={"ok": True, "version": "1"}))
    c = client()
    assert await c.health() and await c.health()
    assert route.call_count == 1
    assert "X-Aegis-Signature" not in route.calls[0].request.headers


@respx.mock
async def test_unreachable_agent_is_unhealthy_not_an_error() -> None:
    respx.get(f"{BASE}/health").mock(side_effect=httpx.ConnectError("down"))
    assert await client().health() is False
    respx.get(f"{BASE}/v1/state").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(SourceUnavailable):
        await client().state()


@respx.mock
async def test_reveal_client_closes_then_reads() -> None:
    order: list[str] = []

    def close(request: httpx.Request) -> httpx.Response:
        _verify(request)
        order.append("close")
        return httpx.Response(200, json={"closed": True})

    def reveal(request: httpx.Request) -> httpx.Response:
        _verify(request)
        order.append("reveal")
        return httpx.Response(200, json={"service": "vote", "file": "vote/app.py",
                                         "fault_type": "off_by_one", "description": "d",
                                         "diff": "-", "method": "llm", "attempts": 1})

    respx.post(f"{BASE}/v1/runs/run_1/close").mock(side_effect=close)
    respx.get(f"{BASE}/v1/runs/run_1/reveal").mock(side_effect=reveal)
    rec = await RevealClient(BASE, KR).reveal("run_1")
    assert rec.fault_type == "off_by_one" and order == ["close", "reveal"]


@respx.mock
async def test_polling_rides_out_transient_errors_until_the_job_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("aegis.core.resilience.random.uniform", lambda a, b: 0.0)  # no backoff
    respx.post(f"{BASE}/v1/patch/apply").mock(
        return_value=httpx.Response(202, json={"job_id": "j"}))
    calls = 0

    def status(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 3:  # one read's worth of retries: the tunnel dropped
            raise httpx.ConnectError("blip")
        if calls <= 6:  # the agent restarting
            return httpx.Response(503)
        return httpx.Response(200, json={"job_id": "j", "kind": "patch_apply", "status": "done",
                                         "result": {"applied": True, "diff": "d",
                                                    "build_ok": True, "ok": True}})

    respx.get(f"{BASE}/v1/jobs/j").mock(side_effect=status)
    result = await client().patch_apply("run_1", [Edit(path="a.py", search="x", replace="y")])
    assert result.ok and calls == 7

    # Still bounded: a status that never answers ends at the job's deadline.
    respx.get(f"{BASE}/v1/jobs/j").mock(side_effect=httpx.ConnectError("gone"))
    with pytest.raises(TimeoutExceeded):
        await client(deadlines={"patch_apply": 0.05}).patch_apply(
            "run_1", [Edit(path="a.py", search="x", replace="y")])
