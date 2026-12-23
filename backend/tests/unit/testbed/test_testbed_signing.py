"""The agent accepts only signed requests (aegis.md section 6, DESIGN.md section 3)."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from tb_fakes import FakeDocker, SourceAwareProbe, no_sleep

from aegis.core.errors import ConfigError
from aegis.core.signing import Keyring, Verifier, sign
from aegis.testbed.app import create_app
from aegis.testbed.config import AgentSettings
from aegis.testbed.service import TestbedAgent

OLD = "old:" + "o" * 40
NEW = "new:" + "n" * 40


@pytest.fixture
def client(settings: AgentSettings) -> Iterator[TestClient]:
    probe = SourceAwareProbe()
    agent = TestbedAgent(settings, FakeDocker(), probe_fn=probe, sleep=no_sleep)
    probe.agent = agent
    # Verifies with both keys: the rotation window.
    app = create_app(agent, Verifier(Keyring.parse(f"{NEW},{OLD}")))
    with TestClient(app) as c:
        yield c


def signed(keys: str, method: str, path: str, body: bytes = b"", **kw: float) -> dict[str, str]:
    return sign(Keyring.parse(keys), method, path, body, **kw)


def test_health_is_the_only_unsigned_route_and_says_nothing_else(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert set(r.json()) == {"ok", "version"}
    assert client.post("/health").status_code == 401


@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/testbeds"), ("GET", "/v1/state"), ("POST", "/v1/reset"),
    ("POST", "/v1/testbeds/voting/start"), ("GET", "/v1/source/tree"),
    ("GET", "/v1/runs/r1/reveal"), ("GET", "/does-not-exist"),
])
def test_unsigned_requests_are_rejected_before_routing(
    client: TestClient, method: str, path: str
) -> None:
    r = client.request(method, path)
    assert r.status_code == 401
    assert r.json() == {"error": "UNSIGNED"}


def test_signed_request_is_accepted(client: TestClient) -> None:
    r = client.get("/v1/testbeds", headers=signed(NEW, "GET", "/v1/testbeds"))
    assert r.status_code == 200
    assert {t["id"] for t in r.json()} == {"voting", "boutique"}


def test_rotation_old_key_still_verifies(client: TestClient) -> None:
    r = client.get("/v1/testbeds", headers=signed(OLD, "GET", "/v1/testbeds"))
    assert r.status_code == 200


def test_unknown_key_is_rejected(client: TestClient) -> None:
    other = "other:" + "x" * 40
    r = client.get("/v1/testbeds", headers=signed(other, "GET", "/v1/testbeds"))
    assert r.status_code == 401
    assert r.json() == {"error": "BAD_SIGNATURE"}


def test_bad_signature_is_rejected(client: TestClient) -> None:
    headers = signed(NEW, "GET", "/v1/testbeds")
    headers["X-Aegis-Signature"] = "0" * 64
    assert client.get("/v1/testbeds", headers=headers).json() == {"error": "BAD_SIGNATURE"}


def test_signature_binds_the_body(client: TestClient) -> None:
    body = json.dumps({"run_id": "r1", "allow_llm": False}).encode()
    headers = signed(NEW, "POST", "/v1/break", body)
    tampered = json.dumps({"run_id": "r2", "allow_llm": False}).encode()
    r = client.post("/v1/break", content=tampered,
                    headers={**headers, "content-type": "application/json"})
    assert r.status_code == 401


def test_signature_binds_the_path_and_query(client: TestClient) -> None:
    headers = signed(NEW, "GET", "/v1/samples?since=0")
    assert client.get("/v1/samples?since=0", headers=headers).status_code == 200
    headers = signed(NEW, "GET", "/v1/samples?since=0")
    assert client.get("/v1/samples?since=5", headers=headers).status_code == 401
    headers = signed(NEW, "GET", "/v1/testbeds")
    assert client.get("/v1/state", headers=headers).status_code == 401


def test_replay_is_rejected(client: TestClient) -> None:
    headers = signed(NEW, "GET", "/v1/testbeds")
    assert client.get("/v1/testbeds", headers=headers).status_code == 200
    r = client.get("/v1/testbeds", headers=headers)
    assert r.status_code == 401
    assert r.json() == {"error": "REPLAY"}


def test_stale_request_is_rejected(client: TestClient) -> None:
    headers = signed(NEW, "GET", "/v1/testbeds", now=time.time() - 3600)
    r = client.get("/v1/testbeds", headers=headers)
    assert r.json() == {"error": "STALE_REQUEST"}


def test_body_is_verified_then_parsed_once(client: TestClient) -> None:
    body = json.dumps({"pattern": "redis", "service": None}).encode()
    headers = {**signed(NEW, "POST", "/v1/source/search", body),
               "content-type": "application/json"}
    r = client.post("/v1/source/search", content=body, headers=headers)
    # Verified and routed: the agent answers (no testbed running -> 409).
    assert r.status_code == 409


def test_oversized_body_is_refused(client: TestClient) -> None:
    body = b"x" * 1_100_000
    r = client.post("/v1/source/search", content=body,
                    headers=signed(NEW, "POST", "/v1/source/search", body))
    assert r.status_code == 413


def test_fail_closed_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from aegis.testbed import __main__ as entry

    monkeypatch.delenv("AEGIS_SIGNING_KEYS", raising=False)
    with pytest.raises(ConfigError):
        entry.main()
