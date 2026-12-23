"""In-memory stand-ins for the repository, testbed agent, reveal client and
dispatcher. The fake repository applies the same domain guards as ``Repo``;
the SQL versions of those guards are covered by tests/integration."""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from typing import Any

from aegis.contracts.testbed import (
    AgentState,
    Phase,
    ProbeResult,
    ProbeStep,
    Reveal,
    Sample,
    Samples,
    ServiceInfo,
    TestbedInfo,
)
from aegis.core.errors import CapReached, DomainError, NotFoundError, SourceUnavailable
from aegis.domain import ACTIVE_WORK, TERMINAL, RunStatus, check_transition
from aegis.llm.base import ModelBudgetExhausted
from aegis.persistence.repo import JOB_MAX_AGE_S, MSG_RESETTING, MSG_RUN_STOPPED, ORPHAN_GRACE_S

_MARKERS = {"broken": "broken_at", "investigating": "detected_at", "applying": "approved_at",
            "fixed": "fixed_at"}


class FakeRepo:
    def __init__(self) -> None:
        self.session: dict[str, Any] = {"id": 1, "session_id": None, "token_hash": None,
                                        "testbed_id": None, "current_run_id": None,
                                        "started_at": None, "last_seen_at": None,
                                        "reset_required": False}
        self.runs: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.samples: dict[str, list[dict[str, Any]]] = {}
        self.usage_rows: dict[tuple[date, str], int] = {}
        self.reveals: dict[str, dict[str, Any]] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self._ids = itertools.count(1)

    # sessions
    async def get_session(self) -> dict[str, Any]:
        return dict(self.session)

    def _clear(self) -> dict[str, Any]:
        old = {"session_id": self.session["session_id"],
               "current_run_id": self.session["current_run_id"]}
        for k in ("session_id", "token_hash", "testbed_id", "current_run_id", "started_at",
                  "last_seen_at"):
            self.session[k] = None
        return old

    async def expire_idle(self, cutoff: datetime) -> dict[str, Any] | None:
        s = self.session
        if s["token_hash"] and s["last_seen_at"] < cutoff:
            s["reset_required"] = True
            return self._clear()
        return None

    async def acquire_session(self, token_hash: str, session_id: str, now: datetime) -> bool:
        if self.session["token_hash"] is not None:
            return False
        self.session.update(session_id=session_id, token_hash=token_hash, started_at=now,
                            last_seen_at=now, testbed_id=None, current_run_id=None)
        return True

    async def touch_session(self, token_hash: str, now: datetime, cutoff: datetime
                            ) -> dict[str, Any] | None:
        s = self.session
        if s["token_hash"] == token_hash and s["last_seen_at"] >= cutoff:
            s["last_seen_at"] = now
            return dict(s)
        return None

    async def end_session(self, session_id: str, *, require_reset: bool = False
                          ) -> dict[str, Any] | None:
        if self.session["session_id"] != session_id:
            return None
        self.session["reset_required"] = self.session["reset_required"] or require_reset
        return self._clear()

    async def require_reset(self) -> None:
        self.session["reset_required"] = True

    async def clear_reset_required(self) -> None:
        self.session["reset_required"] = False

    def _check_session(self, session_id: str) -> None:
        if self.session["session_id"] != session_id:
            raise DomainError("your session has ended", code="SESSION_EXPIRED")
        cur = self.session["current_run_id"]
        if cur and RunStatus(self.runs[cur]["status"]) not in TERMINAL:
            raise DomainError("a run is already in progress", code="RUN_ACTIVE")
        if self.session["reset_required"] or self._pending("reset"):
            raise DomainError(MSG_RESETTING, code="RESETTING")

    async def set_session_testbed(self, session_id: str, testbed_id: str | None) -> None:
        self._check_session(session_id)
        self.session.update(testbed_id=testbed_id, current_run_id=None)

    async def clear_current_run(self, session_id: str) -> None:
        if self.session["session_id"] == session_id:
            self.session["current_run_id"] = None

    async def create_run(self, session_id: str, run_id: str, testbed_id: str, now: datetime,
                         *, demo_cap: int | None = None) -> dict[str, Any]:
        self._check_session(session_id)
        if demo_cap is not None and not await self.take_daily("demos", demo_cap, now.date()):
            raise CapReached("Today's demos are used up. Try again tomorrow")
        row = {"id": run_id, "session_id": session_id, "testbed_id": testbed_id,
               "status": "breaking", "attempt": 1, "outcome": None, "headline": None,
               "error": None, "diagnosis": None, "patch": None, "test_result": None,
               "verification": None, "learnings": None, "model_calls": 0, "event_seq": 0,
               "status_history": [{"status": "breaking", "at": now.isoformat()}],
               "created_at": now, "updated_at": now, "ended_at": None, "broken_at": None,
               "detected_at": None, "approved_at": None, "fixed_at": None}
        self.runs[run_id] = row
        self.session["current_run_id"] = run_id
        return dict(row)

    # runs
    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.runs.get(run_id)
        return dict(row) if row else None

    async def transition(self, run_id: str, status: str, now: datetime, *,
                         expect: frozenset[str] | None = None, **fields: Any) -> dict[str, Any]:
        row = self.runs.get(run_id)
        if row is None:
            raise NotFoundError("no such run")
        if expect is not None and row["status"] not in expect:
            raise DomainError("wrong status", code="WRONG_STATUS")
        check_transition(row["status"], status)
        dst = RunStatus(status).value
        if row["status"] != dst:
            row["status_history"] = [*row["status_history"], {"status": dst,
                                                              "at": now.isoformat()}]
            marker = _MARKERS.get(dst)
            if marker and marker not in fields and row[marker] is None:
                row[marker] = now
            if RunStatus(dst) in TERMINAL:
                row["ended_at"] = now
        row.update(status=dst, updated_at=now, **fields)
        return dict(row)

    async def list_runs(self, *, status: str | None = None, testbed: str | None = None,
                        q: str | None = None, limit: int = 50, before: str | None = None
                        ) -> list[dict[str, Any]]:
        rows = sorted(self.runs.values(), key=lambda r: r["id"], reverse=True)
        rows = [r for r in rows if (not status or r["status"] == status)
                and (not testbed or r["testbed_id"] == testbed)
                and (not before or r["id"] < before)
                and (not q or q.lower() in (r["id"] + (r["headline"] or "")).lower())]
        return [dict(r) for r in rows[:limit]]

    async def count_model_call(self, run_id: str, *, run_budget: int, daily_cap: int,
                               day: date) -> int:
        if self.usage_rows.get((day, "model_calls"), 0) >= daily_cap:
            raise ModelBudgetExhausted("daily")
        row = self.runs[run_id]
        if row["model_calls"] >= run_budget:
            raise ModelBudgetExhausted("run")
        self.usage_rows[(day, "model_calls")] = self.usage_rows.get((day, "model_calls"), 0) + 1
        row["model_calls"] += 1
        return int(row["model_calls"])

    # events
    async def add_event(self, run_id: str, *, agent: str, kind: str, title: str, message: str,
                        detail: dict[str, Any] | None = None) -> int:
        row = self.runs.get(run_id)
        if row is None:
            raise NotFoundError("no such run")
        row["event_seq"] += 1
        self.events.append({"id": next(self._ids), "run_id": run_id, "seq": row["event_seq"],
                            "at": row["updated_at"], "agent": agent, "kind": kind,
                            "title": title, "message": message, "detail": detail or {}})
        return int(row["event_seq"])

    async def list_events(self, run_id: str, after: int = 0, limit: int = 500,
                          kind: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.events if e["run_id"] == run_id and e["seq"] > after
                and (kind is None or e["kind"] == kind)][:limit]

    async def search_events(self, *, q: str | None = None, agent: str | None = None,
                            kind: str | None = None, run_id: str | None = None,
                            testbed: str | None = None, status: str | None = None,
                            limit: int = 100, before_id: int | None = None
                            ) -> list[dict[str, Any]]:
        out = [e for e in reversed(self.events)
               if (not agent or e["agent"] == agent) and (not kind or e["kind"] == kind)
               and (not testbed or self.runs[e["run_id"]]["testbed_id"] == testbed)
               and (not status or self.runs[e["run_id"]]["status"] == status)
               and (not run_id or e["run_id"] == run_id)
               and (not before_id or e["id"] < before_id)
               and (not q or q.lower() in (e["title"] + e["message"]).lower())]
        return out[:limit]

    # samples
    async def add_samples(self, run_id: str, samples: list[dict[str, Any]]) -> None:
        have = {s["at"] for s in self.samples.get(run_id, [])}
        self.samples.setdefault(run_id, []).extend(s for s in samples if s["at"] not in have)

    async def list_samples(self, run_id: str, limit: int = 2000) -> list[dict[str, Any]]:
        return sorted(self.samples.get(run_id, []), key=lambda s: s["at"])[:limit]

    # usage
    async def take_daily(self, key: str, cap: int, day: date) -> bool:
        n = self.usage_rows.get((day, key), 0)
        if cap <= 0 or n >= cap:
            return False
        self.usage_rows[(day, key)] = n + 1
        return True

    async def give_back_daily(self, key: str, day: date) -> None:
        if self.usage_rows.get((day, key), 0) > 0:
            self.usage_rows[(day, key)] -= 1

    async def usage(self, day: date) -> dict[str, int]:
        return {k: v for (d, k), v in self.usage_rows.items() if d == day}

    # reveals
    async def get_reveal(self, run_id: str) -> dict[str, Any] | None:
        return self.reveals.get(run_id)

    async def save_reveal(self, run_id: str, reveal: dict[str, Any]) -> None:
        if RunStatus(self.runs[run_id]["status"]) in TERMINAL:
            self.reveals.setdefault(run_id, dict(reveal))

    # jobs
    async def insert_job(self, job_id: str, kind: str, payload: dict[str, Any]) -> None:
        # ``age_s`` stands in for the SQL ``coalesce(started_at, created_at)`` age.
        self.jobs[job_id] = {"id": job_id, "kind": kind, "payload": payload,
                             "status": "queued", "attempts": 0, "error": None, "age_s": 0.0}

    async def claim_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        if job is None or job["status"] != "queued":
            return None
        job.update(status="running", attempts=job["attempts"] + 1)
        return dict(job)

    async def claim_next(self) -> dict[str, Any] | None:
        for job_id, job in self.jobs.items():
            if job["status"] == "queued":
                return await self.claim_job(job_id)
        return None

    async def finish_job(self, job_id: str, status: str, error: str | None = None) -> None:
        if self.jobs[job_id]["status"] in ("queued", "running"):
            self.jobs[job_id].update(status=status, error=error)

    def _pending(self, kind: str, max_age_s: float = JOB_MAX_AGE_S) -> bool:
        return any(j["kind"] == kind and j["status"] in ("queued", "running")
                   and j["age_s"] < max_age_s for j in self.jobs.values())

    async def has_pending_job(self, kind: str, max_age_s: float = JOB_MAX_AGE_S) -> bool:
        return self._pending(kind, max_age_s)

    def _fail_runs(self, run_ids: list[str], now: datetime) -> list[str]:
        failed = []
        for run_id in sorted({r for r in run_ids if r}):
            row = self.runs.get(run_id)
            if row is None or RunStatus(row["status"]) in TERMINAL:
                continue
            row["status_history"] = [*row["status_history"],
                                     {"status": "failed", "at": now.isoformat()}]
            row.update(status="failed", outcome="error", error=MSG_RUN_STOPPED,
                       updated_at=now, ended_at=now)
            row["event_seq"] += 1
            self.events.append({"id": next(self._ids), "run_id": run_id,
                                "seq": row["event_seq"], "at": now, "agent": "system",
                                "kind": "error", "title": "The run stopped",
                                "message": MSG_RUN_STOPPED, "detail": {"outcome": "error"}})
            failed.append(run_id)
        return failed

    def _fail_jobs(self, jobs: list[dict[str, Any]], error: str, now: datetime) -> None:
        for j in jobs:
            j.update(status="failed", error=error)
        if jobs:
            self._fail_runs([j["payload"].get("run_id") for j in jobs], now)
            self.session["reset_required"] = True

    async def fail_runs(self, run_ids: list[str], now: datetime, *,
                        require_reset: bool = False) -> list[str]:
        failed = self._fail_runs(run_ids, now)
        if require_reset:
            self.session["reset_required"] = True
        return failed

    async def fail_stale_running(self, now: datetime | None = None) -> list[str]:
        stale = [j for j in self.jobs.values() if j["status"] == "running"]
        self._fail_jobs(stale, "runner restarted", now or datetime.now().astimezone())
        return [j["id"] for j in stale]

    async def fail_running_job(self, job_id: str, now: datetime) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job["status"] != "running":
            return False
        self._fail_jobs([job], "the runner died mid-job", now)
        return True

    async def fail_stale_work(self, now: datetime, *, max_age_s: float = JOB_MAX_AGE_S,
                              grace_s: float = ORPHAN_GRACE_S) -> dict[str, list[str]]:
        jobs = [j for j in self.jobs.values() if j["status"] in ("queued", "running")
                and j["age_s"] >= max_age_s]
        for j in jobs:
            j.update(status="failed", error="stale: no progress in time")
        live = {j["payload"].get("run_id") for j in self.jobs.values()
                if j["status"] in ("queued", "running")}
        orphans = [r["id"] for r in self.runs.values()
                   if RunStatus(r["status"]) in ACTIVE_WORK and r["id"] not in live
                   and r["updated_at"] < now - timedelta(seconds=grace_s)]
        runs = self._fail_runs([j["payload"].get("run_id") for j in jobs] + orphans, now)
        if jobs or runs:
            self.session["reset_required"] = True
        return {"jobs": [j["id"] for j in jobs], "runs": runs}

    async def analytics_rows(self, limit: int = 1000) -> list[dict[str, Any]]:
        out = []
        for r in sorted(self.runs.values(), key=lambda r: r["id"], reverse=True)[:limit]:
            rv = self.reveals.get(r["id"])
            out.append({**r, "fault_type": rv["fault_type"] if rv else None,
                        "steps": sum(e["run_id"] == r["id"] for e in self.events),
                        "stage_marks": [{"stage": e["detail"].get("stage"),
                                         "at": e["at"].isoformat()} for e in self.events
                                        if e["run_id"] == r["id"] and e["kind"] == "stage"]})
        return out


def probe(ok: bool) -> ProbeResult:
    return ProbeResult(ok=ok, at=1766500000.0, steps=[
        ProbeStep(name="Cast a vote", ok=ok, status=200 if ok else 500, latency_ms=12.0)])


class FakeTestbed:
    def __init__(self) -> None:
        self.online = True
        self.phase = Phase.RUNNING
        self.active: str | None = "voting"
        self.calls: list[str] = []
        self.health_forgotten = 0

    def _need_online(self) -> None:
        if not self.online:
            raise SourceUnavailable("testbed agent unreachable")

    async def health(self) -> bool:
        self.calls.append("health")
        return self.online

    def forget_health(self) -> None:
        self.health_forgotten += 1

    async def testbeds(self) -> list[TestbedInfo]:
        self._need_online()
        return [TestbedInfo(id="voting", name="Voting app",
                            services=[ServiceInfo(name="vote", language="Python", breakable=True)],
                            approx_memory_mb=600, approx_start_s=40)]

    async def state(self) -> AgentState:
        self._need_online()
        self.calls.append("state")
        return AgentState(active=self.active, phase=self.phase, results_path="/results")

    async def close_run(self, run_id: str) -> None:
        self._need_online()
        self.calls.append(f"close:{run_id}")

    async def start_testbed(self, testbed_id: str) -> str:
        self._need_online()
        self.calls.append(f"start:{testbed_id}")
        return "ajb_1"

    async def probe(self) -> ProbeResult:
        self._need_online()
        self.calls.append("probe")
        return probe(self.phase is Phase.RUNNING)

    async def samples(self, since: float = 0.0) -> Samples:
        self._need_online()
        return Samples(samples=[Sample(at=since + 5, ok=False, latency_ms=30.0,
                                       failed=["Cast a vote"])])


class FakeReveal:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def reveal(self, run_id: str) -> Reveal:
        self.calls.append(run_id)
        return Reveal(service="worker", file="worker/Program.cs", fault_type="comparison_flip",
                      description="flipped a comparison", diff="--- a\n+++ b\n",
                      method="mutation", attempts=1)


class FakeDispatcher:
    def __init__(self, repo: FakeRepo | None = None) -> None:
        self.jobs: list[tuple[str, dict[str, Any]]] = []
        self.repo = repo
        self.fail = False

    async def dispatch(self, kind: str, payload: dict[str, Any]) -> str:
        if self.fail:
            from aegis.core.errors import ExternalServiceError

            raise ExternalServiceError("queue down", retryable=False)
        job_id = f"job_{len(self.jobs)}"
        self.jobs.append((kind, payload))
        if self.repo is not None:
            await self.repo.insert_job(job_id, kind, payload)
        return job_id
