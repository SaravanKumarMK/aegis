"""What every route needs, and the session rules shared by them."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from fastapi import Request

from aegis.api.ratelimit import TokenBucketLimiter
from aegis.clients.reveal import RevealClient
from aegis.clients.testbed import TestbedClient
from aegis.contracts.testbed import ProbeResult, TestbedInfo
from aegis.core.clock import SYSTEM_CLOCK, Clock
from aegis.core.config import Settings
from aegis.core.errors import AegisError, AuthenticationError, DomainError, NotFoundError
from aegis.core.logging import get_logger
from aegis.domain import RunStatus
from aegis.persistence.repo import Repo
from aegis.ports import JobDispatcher

log = get_logger(__name__)

SESSION_HEADER = "X-Aegis-Session"
OFFLINE_MESSAGE = (
    "Aegis works only while its demo services are turned on. They are off right now."
)
TESTBED_CACHE_S = 60.0
PROBE_CACHE_S = 5.0


class SessionBusy(AegisError):
    code = "BUSY"
    http_status = 409

    def __init__(self, seconds_left: int) -> None:
        super().__init__("Someone is running a demo")
        self.seconds_left = seconds_left


class CapReached(AegisError):
    code = "CAP_REACHED"
    http_status = 429


@dataclass
class ApiDeps:
    settings: Settings
    repo: Repo
    testbed: TestbedClient
    reveal: RevealClient
    dispatcher: JobDispatcher
    clock: Clock = SYSTEM_CLOCK
    limiter: TokenBucketLimiter = field(default_factory=TokenBucketLimiter)
    _testbeds: tuple[float, list[TestbedInfo]] | None = None
    _probe: tuple[float, ProbeResult] | None = None

    def now(self) -> datetime:
        return self.clock.now()

    @property
    def idle(self) -> timedelta:
        return timedelta(seconds=self.settings.session_idle_s)

    def app_url(self, path: str = "/app") -> str:
        return f"{self.settings.public_testbed_url.rstrip('/')}{path.rstrip('/')}/"

    async def testbeds(self) -> list[TestbedInfo]:
        now = time.monotonic()
        if self._testbeds is None or now - self._testbeds[0] > TESTBED_CACHE_S:
            self._testbeds = (now, await self.testbed.testbeds())
        return self._testbeds[1]

    async def fresh_probe(self) -> ProbeResult:
        """A live probe, at most one per ``PROBE_CACHE_S`` across all visitors."""
        now = time.monotonic()
        if self._probe is None or now - self._probe[0] > PROBE_CACHE_S:
            self._probe = (now, await self.testbed.probe())
        return self._probe[1]


def get_deps(request: Request) -> ApiDeps:
    deps: ApiDeps = request.app.state.deps
    return deps


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def seconds_left(deps: ApiDeps, sess: dict[str, Any]) -> int:
    last = sess.get("last_seen_at")
    if not sess.get("token_hash") or last is None:
        return 0
    left = int((last + deps.idle - deps.now()).total_seconds())
    return max(0, min(left, deps.settings.session_idle_s))


async def cancel_run(deps: ApiDeps, run_id: str | None, why: str) -> None:
    if not run_id:
        return
    try:
        await deps.repo.transition(run_id, RunStatus.CANCELLED, deps.now(), error=why)
    except (DomainError, NotFoundError):
        return  # already terminal, or gone: nothing to cancel


async def end_and_reset(deps: ApiDeps, old: dict[str, Any], why: str) -> None:
    """After a session ends: stop its run and put the testbed back to clean source."""
    await cancel_run(deps, old.get("current_run_id"), why)
    await deps.dispatcher.dispatch(
        "reset", {"session_id": old.get("session_id"), "end_session": True}
    )


async def sweep_expired(deps: ApiDeps) -> None:
    """Lazy expiry: nothing runs on a timer, so every request checks."""
    old = await deps.repo.expire_idle(deps.now() - deps.idle)
    if old:
        log.info("session expired", session_id=old.get("session_id"))
        await end_and_reset(deps, old, "The session ended after 15 minutes without activity")


async def require_session(deps: ApiDeps, request: Request) -> dict[str, Any]:
    """The holder's session row, refreshed, or a typed refusal."""
    token = request.headers.get(SESSION_HEADER, "").strip()
    if not token:
        raise AuthenticationError("Start a session first", code="NO_SESSION")
    await sweep_expired(deps)
    now = deps.now()
    sess = await deps.repo.touch_session(token_hash(token), now, now - deps.idle)
    if sess is not None:
        return sess
    # Expired, replaced or never valid: one answer, so the UI drops the token
    # and asks again (POST /api/session then says whether someone else holds it).
    raise AuthenticationError("Your session has ended. Start a new one", code="SESSION_EXPIRED")
