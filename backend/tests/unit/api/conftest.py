from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from aegis.api.app import create_app
from aegis.api.deps import ApiDeps
from aegis.api.ratelimit import TokenBucketLimiter
from aegis.core.clock import FrozenClock
from aegis.core.config import Settings
from api.fakes import FakeDispatcher, FakeRepo, FakeReveal, FakeTestbed

KEYS = "k1:" + "s" * 40


def make_settings(**over: object) -> Settings:
    base: dict[str, object] = {
        "AEGIS_DATABASE_URL": "postgresql://x/y", "AEGIS_SIGNING_KEYS": KEYS,
        "AEGIS_TESTBED_AGENT_URL": "http://agent:8002", "AEGIS_RUNNER_URL": "http://runner:8001",
        "AEGIS_PUBLIC_TESTBED_URL": "http://localhost:8090",
        "AEGIS_ALLOWED_ORIGINS": "http://localhost:3000", "GEMINI_API_KEY": "",
        "GOOGLE_API_KEY": "",
    }
    base.update(over)
    return Settings(**base)  # type: ignore[arg-type]


@dataclass
class Api:
    client: TestClient
    deps: ApiDeps
    repo: FakeRepo
    testbed: FakeTestbed
    reveal: FakeReveal
    dispatcher: FakeDispatcher
    clock: FrozenClock

    def session(self) -> dict[str, str]:
        resp = self.client.post("/api/session")
        assert resp.status_code == 201, resp.text
        return {"X-Aegis-Session": resp.json()["token"]}


@pytest.fixture
def api() -> Iterator[Api]:
    repo, testbed, reveal = FakeRepo(), FakeTestbed(), FakeReveal()
    dispatcher, clock = FakeDispatcher(repo), FrozenClock()
    deps = ApiDeps(settings=make_settings(), repo=repo, testbed=testbed,  # type: ignore[arg-type]
                   reveal=reveal, dispatcher=dispatcher, clock=clock,  # type: ignore[arg-type]
                   limiter=TokenBucketLimiter(capacity=10_000, refill_per_s=1000))
    with TestClient(create_app(deps)) as client:
        yield Api(client, deps, repo, testbed, reveal, dispatcher, clock)
