"""What every route needs, and the session rules shared by them."""

from __future__ import annotations

import asyncio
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
from aegis.core.errors import (
    AegisError,
    AuthenticationError,
    CapReached,
    DomainError,
    NotFoundError,
)
from aegis.core.logging import get_logger
from aegis.domain import RunStatus
from aegis.persistence.repo import MSG_RESETTING, Repo
from aegis.ports import JobDispatcher

__all__ = ["CapReached"]  # re-exported: the routers raise it from here

log = get_logger(__name__)

SESSION_HEADER = "X-Aegis-Session"
OFFLINE_MESSAGE = (
    "Aegis works only while its demo services are turned on. They are off right now."
)
TESTBED_CACHE_S = 60.0
PROBE_CACHE_S = 5.0
# The staleness sweep is a write; status is polled, so one sweep per window
# per API instance is plenty.
STALE_SWEEP_EVERY_S = 30.0


class SessionBusy(AegisError):
    code = "BUSY"
    http_status = 409

    def __init__(self, seconds_left: int) -> None:
        super().__init__("Someone is running a demo")
        self.seconds_left = seconds_left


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
    _probe: tuple[float, ProbeResult | AegisError] | None = None
    _probe_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _stale_swept_at: datetime | None = None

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
        """A live probe, at most one per ``PROBE_CACHE_S`` across all visitors.
        Single-flight, and a failure is cached too, so a down agent is not
        hammered by every waiting request."""
        async with self._probe_lock:
            now = time.monotonic()
            if self._probe is None or now - self._probe[0] > PROBE_CACHE_S:
                try:
                    self._probe = (now, await self.testbed.probe())
                except AegisError as exc:
                    self._probe = (now, exc)
            result = self._probe[1]
        if isinstance(result, AegisError):
            raise result
        return result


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


async def dispatch_reset(deps: ApiDeps, payload: dict[str, Any]) -> None:
    """Send a reset that is already owed (``reset_required`` is set). A lost
    dispatch is not an error for the caller: start and break re-send it."""
    try:
        await deps.dispatcher.dispatch("reset", payload)
    except Exception as exc:  # noqa: BLE001 - the owed flag keeps the reset alive
        log.error("reset dispatch failed; start and break will re-send it",
                  error_type=type(exc).__name__)


async def request_reset(deps: ApiDeps, payload: dict[str, Any]) -> None:
    await deps.repo.require_reset()
    await dispatch_reset(deps, payload)


async def refuse_while_resetting(deps: ApiDeps, sess: dict[str, Any]) -> None:
    """Start and break wait for a pending reset; an owed reset with none
    pending (its dispatch or job was lost) is re-sent first."""
    pending = await deps.repo.has_pending_job("reset")
    if sess.get("reset_required") and not pending:
        await dispatch_reset(deps, {"session_id": sess["session_id"], "end_session": False,
                                    "keep_run": True})
        pending = True
    if pending:
        raise DomainError(MSG_RESETTING, code="RESETTING")


async def end_and_reset(deps: ApiDeps, old: dict[str, Any], why: str) -> None:
    """After a session ended (which owed the reset in the same statement):
    stop its run and put the testbed back to clean source."""
    await cancel_run(deps, old.get("current_run_id"), why)
    await dispatch_reset(deps, {"session_id": old.get("session_id"), "end_session": True})


async def sweep_expired(deps: ApiDeps) -> None:
    """Lazy expiry: nothing runs on a timer, so every request checks."""
    old = await deps.repo.expire_idle(deps.now() - deps.idle)
    if old:
        log.info("session expired", session_id=old.get("session_id"))
        await end_and_reset(deps, old, "The session ended after 15 minutes without activity")


async def sweep_stale(deps: ApiDeps) -> None:
    """Lazy staleness: a job whose process died never ends its run, so the
    status poll ends it, at most once per ``STALE_SWEEP_EVERY_S``."""
    now = deps.now()
    last = deps._stale_swept_at
    if last is not None and (now - last).total_seconds() < STALE_SWEEP_EVERY_S:
        return
    deps._stale_swept_at = now
    try:
        found = await deps.repo.fail_stale_work(now)
    except Exception as exc:  # noqa: BLE001 - housekeeping must not break the status poll
        log.warning("staleness sweep failed; the next poll retries",
                    error_type=type(exc).__name__)
        return
    if found["jobs"] or found["runs"]:
        log.warning("failed stale work", jobs=found["jobs"], runs=found["runs"])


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
