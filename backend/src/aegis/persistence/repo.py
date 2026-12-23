"""Every SQL statement the control plane runs.

Interpolated SQL fragments are module constants or column names from a fixed
allowlist; every value is a bind parameter (hence the S608 suppressions).

Time that drives a rule (session idle, stage timestamps) is passed in from the
caller's ``Clock`` so the rules are testable; row defaults use ``now()``.
Guards live in the SQL itself (single-row guarded updates, ``FOR UPDATE``), so
they hold across any number of API instances.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from aegis.core.errors import CapReached, DomainError, NotFoundError
from aegis.domain import ACTIVE_WORK, TERMINAL, RunStatus, check_transition
from aegis.llm.base import ModelBudgetExhausted

Row = dict[str, Any]

# A job older than this cannot still be running: it is the Cloud Run task
# timeout, so the process that held it has been killed by now.
JOB_MAX_AGE_S = 3600.0
# A live run with no live job is an orphan once it has been still this long;
# the grace covers the gap between creating a run and dispatching its job.
ORPHAN_GRACE_S = 120.0
MSG_RUN_STOPPED = "The run stopped unexpectedly"
MSG_RESETTING = "The demo is being reset. Try again in a moment"
_TERMINAL_VALUES = [s.value for s in TERMINAL]
_LIVE_JOB = (
    "status IN ('queued', 'running')"
    " AND coalesce(started_at, created_at) > now() - make_interval(secs => {age})"
)
# Moves runs straight to ``failed``. Legal from every live status (see
# ``domain.TRANSITIONS``), so the per-row ``check_transition`` is not needed;
# the event row tells the timeline why.
_FAIL_RUNS = (
    "WITH f AS (UPDATE runs SET status = 'failed', outcome = 'error', error = $2,"
    " updated_at = $3, ended_at = $3, event_seq = event_seq + 1,"
    " status_history = status_history || $4::jsonb"
    " WHERE id = ANY($1::text[]) AND status <> ALL($5::text[]) RETURNING id, event_seq)"
    " INSERT INTO run_events (run_id, seq, agent, kind, title, message, detail)"
    " SELECT id, event_seq, 'system', 'error', 'The run stopped', $2, $6::jsonb FROM f"
    " RETURNING run_id"
)

_RUN_FIELDS = frozenset(
    {"diagnosis", "patch", "test_result", "verification", "outcome", "error", "attempt",
     "learnings", "headline", "broken_at", "detected_at", "approved_at", "fixed_at"}
)
_TIME_FIELDS = frozenset({"broken_at", "detected_at", "approved_at", "fixed_at"})
# First entry into these statuses stamps a marker used by the samples chart.
_AUTO_MARKERS = {
    RunStatus.BROKEN: "broken_at",
    RunStatus.INVESTIGATING: "detected_at",
    RunStatus.APPLYING: "approved_at",
    RunStatus.FIXED: "fixed_at",
}
_CLEAR_SESSION = (
    "session_id = NULL, token_hash = NULL, testbed_id = NULL, current_run_id = NULL,"
    " started_at = NULL, last_seen_at = NULL"
)
_SUMMARY_COLS = (
    "id, session_id, testbed_id, status, attempt, outcome, headline, error, model_calls,"
    " created_at, updated_at, ended_at, broken_at, detected_at, approved_at, fixed_at,"
    " status_history"
)


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _to_dt(value: Any) -> Any:
    if isinstance(value, int | float):
        from datetime import UTC

        return datetime.fromtimestamp(float(value), tz=UTC)
    return value


class Repo:
    def __init__(self, pool: Any) -> None:
        self.pool = pool

    # ------------------------------------------------------------- sessions
    async def get_session(self) -> Row:
        row = await self.pool.fetchrow("SELECT * FROM sessions WHERE id = 1")
        return dict(row) if row else {}

    async def expire_idle(self, cutoff: datetime) -> Row | None:
        """Clear the session if it was last seen before ``cutoff``; return the
        old holder (``session_id``, ``current_run_id``) or None."""
        # The reset is owed from the same statement that ends the session, so a
        # lost dispatch afterwards is re-sent by the next start or break.
        row = await self.pool.fetchrow(
            "WITH old AS (SELECT session_id, current_run_id FROM sessions WHERE id = 1"  # noqa: S608
            " AND token_hash IS NOT NULL AND last_seen_at < $1 FOR UPDATE)"
            f" UPDATE sessions s SET {_CLEAR_SESSION}, reset_required = true FROM old"
            " WHERE s.id = 1 RETURNING old.session_id, old.current_run_id",
            cutoff,
        )
        return dict(row) if row else None

    async def acquire_session(self, token_hash: str, session_id: str, now: datetime) -> bool:
        row = await self.pool.fetchrow(
            "UPDATE sessions SET session_id = $2, token_hash = $1, started_at = $3,"
            " last_seen_at = $3, testbed_id = NULL, current_run_id = NULL"
            " WHERE id = 1 AND token_hash IS NULL RETURNING session_id",
            token_hash, session_id, now,
        )
        return row is not None

    async def touch_session(self, token_hash: str, now: datetime, cutoff: datetime) -> Row | None:
        """Refresh the holder's last-seen time; None unless ``token_hash`` holds it."""
        row = await self.pool.fetchrow(
            "UPDATE sessions SET last_seen_at = $2 WHERE id = 1 AND token_hash = $1"
            " AND last_seen_at >= $3 RETURNING *",
            token_hash, now, cutoff,
        )
        return dict(row) if row else None

    async def end_session(self, session_id: str, *, require_reset: bool = False) -> Row | None:
        row = await self.pool.fetchrow(
            "WITH old AS (SELECT session_id, current_run_id FROM sessions WHERE id = 1"  # noqa: S608
            " AND session_id = $1 FOR UPDATE)"
            f" UPDATE sessions s SET {_CLEAR_SESSION}, reset_required = reset_required OR $2"
            " FROM old WHERE s.id = 1 RETURNING old.session_id, old.current_run_id",
            session_id, require_reset,
        )
        return dict(row) if row else None

    async def _locked_session(self, conn: Any, session_id: str) -> Row:
        """Lock the session row and check it may start something new. Expiry,
        reset requests and run creation all take this lock, so the checks hold."""
        sess = await conn.fetchrow("SELECT * FROM sessions WHERE id = 1 FOR UPDATE")
        if sess is None or sess["session_id"] != session_id:
            raise DomainError("your session has ended", code="SESSION_EXPIRED")
        if sess["current_run_id"]:
            status = await conn.fetchval(
                "SELECT status FROM runs WHERE id = $1", sess["current_run_id"]
            )
            if status is not None and RunStatus(status) not in TERMINAL:
                raise DomainError("a run is already in progress", code="RUN_ACTIVE")
        if sess["reset_required"] or await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM jobs WHERE kind = 'reset' AND "  # noqa: S608
            + _LIVE_JOB.format(age="$1") + ")",
            JOB_MAX_AGE_S,
        ):
            raise DomainError(MSG_RESETTING, code="RESETTING")
        return dict(sess)

    async def require_reset(self) -> None:
        """Owe a reset; set before every reset dispatch so a lost one is re-sent."""
        await self.pool.execute("UPDATE sessions SET reset_required = true WHERE id = 1")

    async def clear_reset_required(self) -> None:
        """Only a reset that succeeded calls this."""
        await self.pool.execute("UPDATE sessions SET reset_required = false WHERE id = 1")

    async def set_session_testbed(self, session_id: str, testbed_id: str | None) -> None:
        async with self.pool.acquire() as conn, conn.transaction():
            await self._locked_session(conn, session_id)
            await conn.execute(
                "UPDATE sessions SET testbed_id = $1, current_run_id = NULL WHERE id = 1",
                testbed_id,
            )

    async def clear_current_run(self, session_id: str) -> None:
        await self.pool.execute(
            "UPDATE sessions SET current_run_id = NULL WHERE id = 1 AND session_id = $1",
            session_id,
        )

    async def create_run(
        self, session_id: str, run_id: str, testbed_id: str, now: datetime,
        *, demo_cap: int | None = None,
    ) -> Row:
        """Create a run in ``breaking`` for the session holder, refusing when
        the session already has a non-terminal run or owes a reset. With
        ``demo_cap`` the day's demo unit is taken in the same transaction, so a
        refusal never spends one."""
        async with self.pool.acquire() as conn, conn.transaction():
            await self._locked_session(conn, session_id)
            if demo_cap is not None and not await self._take(conn, "demos", demo_cap,
                                                             now.date()):
                raise CapReached("Today's demos are used up. Try again tomorrow")
            row = await conn.fetchrow(
                f"INSERT INTO runs (id, session_id, testbed_id, status, status_history,"  # noqa: S608
                f" created_at, updated_at) VALUES ($1, $2, $3, 'breaking', $4, $5, $5)"
                f" RETURNING {_SUMMARY_COLS}",
                run_id, session_id, testbed_id,
                [{"status": "breaking", "at": now.isoformat()}], now,
            )
            await conn.execute(
                "UPDATE sessions SET current_run_id = $1 WHERE id = 1", run_id
            )
            return dict(row)

    # ----------------------------------------------------------------- runs
    async def get_run(self, run_id: str) -> Row | None:
        row = await self.pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
        return dict(row) if row else None

    async def transition(
        self,
        run_id: str,
        status: str,
        now: datetime,
        *,
        expect: frozenset[str] | None = None,
        **fields: Any,
    ) -> Row:
        """Guarded status change. ``expect`` narrows the legal source statuses
        further (approve only from ``awaiting_approval``)."""
        unknown = set(fields) - _RUN_FIELDS
        if unknown:
            raise ValueError(f"unknown run fields: {sorted(unknown)}")
        dst = RunStatus(status)
        async with self.pool.acquire() as conn, conn.transaction():
            current = await conn.fetchval(
                "SELECT status FROM runs WHERE id = $1 FOR UPDATE", run_id
            )
            if current is None:
                raise NotFoundError("no such run", context={"run_id": run_id})
            if expect is not None and current not in expect:
                raise DomainError(
                    f"the run is {current}, not {' or '.join(sorted(expect))}",
                    code="WRONG_STATUS",
                    context={"status": current},
                )
            check_transition(current, dst)
            sets = ["status = $2", "updated_at = $3"]
            args: list[Any] = [run_id, dst.value, now]

            def add(sql: str, value: Any) -> None:
                args.append(value)
                sets.append(sql.replace("?", f"${len(args)}"))

            if current != dst:
                add("status_history = status_history || ?::jsonb",
                    [{"status": dst.value, "at": now.isoformat()}])
                marker = _AUTO_MARKERS.get(dst)
                if marker and marker not in fields:
                    add(f"{marker} = COALESCE({marker}, ?)", now)
                if dst in TERMINAL:
                    add("ended_at = ?", now)
            for name, value in fields.items():
                add(f"{name} = ?", _to_dt(value) if name in _TIME_FIELDS else value)
            row = await conn.fetchrow(
                f"UPDATE runs SET {', '.join(sets)} WHERE id = $1 RETURNING *", *args  # noqa: S608
            )
            return dict(row)

    async def list_runs(
        self,
        *,
        status: str | None = None,
        testbed: str | None = None,
        q: str | None = None,
        limit: int = 50,
        before: str | None = None,
    ) -> list[Row]:
        where: list[str] = ["TRUE"]
        args: list[Any] = []
        for clause, value in (
            ("status = ?", status),
            ("testbed_id = ?", testbed),
            ("id < ?", before),
        ):
            if value:
                args.append(value)
                where.append(clause.replace("?", f"${len(args)}"))
        if q:
            args.append(_like(q))
            where.append(f"(id ILIKE ${len(args)} OR coalesce(headline, '') ILIKE ${len(args)})")
        args.append(limit)
        rows = await self.pool.fetch(
            f"SELECT {_SUMMARY_COLS} FROM runs WHERE {' AND '.join(where)}"  # noqa: S608
            f" ORDER BY id DESC LIMIT ${len(args)}",
            *args,
        )
        return [dict(r) for r in rows]

    async def count_model_call(
        self, run_id: str, *, run_budget: int, daily_cap: int, day: date
    ) -> int:
        async with self.pool.acquire() as conn, conn.transaction():
            if not await self._take(conn, "model_calls", daily_cap, day):
                raise ModelBudgetExhausted("today's model call cap is spent")
            n = await conn.fetchval(
                "UPDATE runs SET model_calls = model_calls + 1 WHERE id = $1"
                " AND model_calls < $2 RETURNING model_calls",
                run_id, run_budget,
            )
            if n is None:
                # Rolls back the daily increment with the transaction.
                raise ModelBudgetExhausted("this run's model call budget is spent")
            return int(n)

    # --------------------------------------------------------------- events
    async def add_event(
        self, run_id: str, *, agent: str, kind: str, title: str, message: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        async with self.pool.acquire() as conn, conn.transaction():
            seq = await conn.fetchval(
                "UPDATE runs SET event_seq = event_seq + 1 WHERE id = $1 RETURNING event_seq",
                run_id,
            )
            if seq is None:
                raise NotFoundError("no such run", context={"run_id": run_id})
            await conn.execute(
                "INSERT INTO run_events (run_id, seq, agent, kind, title, message, detail)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7)",
                run_id, seq, agent, kind, title[:300], message[:8000], detail or {},
            )
            return int(seq)

    async def list_events(
        self, run_id: str, after: int = 0, limit: int = 500, kind: str | None = None
    ) -> list[Row]:
        rows = await self.pool.fetch(
            "SELECT id, run_id, seq, at, agent, kind, title, message, detail FROM run_events"
            " WHERE run_id = $1 AND seq > $2 AND ($4::text IS NULL OR kind = $4)"
            " ORDER BY seq LIMIT $3",
            run_id, after, limit, kind,
        )
        return [dict(r) for r in rows]

    async def search_events(
        self,
        *,
        q: str | None = None,
        agent: str | None = None,
        kind: str | None = None,
        run_id: str | None = None,
        testbed: str | None = None,
        status: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
    ) -> list[Row]:
        where: list[str] = ["TRUE"]
        args: list[Any] = []
        for clause, value in (
            ("agent = ?", agent), ("kind = ?", kind), ("run_id = ?", run_id),
            ("id < ?", before_id),
            ("run_id IN (SELECT id FROM runs WHERE testbed_id = ?)", testbed),
            ("run_id IN (SELECT id FROM runs WHERE status = ?)", status),
        ):
            if value:
                args.append(value)
                where.append(clause.replace("?", f"${len(args)}"))
        if q:
            args.append(_like(q))
            where.append(f"(title ILIKE ${len(args)} OR message ILIKE ${len(args)})")
        args.append(limit)
        rows = await self.pool.fetch(
            "SELECT id, run_id, seq, at, agent, kind, title, message, detail FROM run_events"  # noqa: S608
            f" WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ${len(args)}",
            *args,
        )
        return [dict(r) for r in rows]

    # -------------------------------------------------------------- samples
    async def add_samples(self, run_id: str, samples: list[Row]) -> None:
        if not samples:
            return
        await self.pool.executemany(
            "INSERT INTO probe_samples (run_id, at, ok, latency_ms, failed)"
            " VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
            [(run_id, s["at"], s["ok"], s["latency_ms"], list(s.get("failed", [])))
             for s in samples],
        )

    async def list_samples(self, run_id: str, limit: int = 2000) -> list[Row]:
        rows = await self.pool.fetch(
            "SELECT at, ok, latency_ms, failed FROM probe_samples WHERE run_id = $1"
            " ORDER BY at LIMIT $2",
            run_id, limit,
        )
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- usage
    @staticmethod
    async def _take(conn: Any, key: str, cap: int, day: date) -> bool:
        if cap <= 0:
            return False
        n = await conn.fetchval(
            "INSERT INTO daily_usage (day, key, count) VALUES ($1, $2, 1)"
            " ON CONFLICT (day, key) DO UPDATE SET count = daily_usage.count + 1"
            " WHERE daily_usage.count < $3 RETURNING count",
            day, key, cap,
        )
        return n is not None

    async def take_daily(self, key: str, cap: int, day: date) -> bool:
        async with self.pool.acquire() as conn:
            return await self._take(conn, key, cap, day)

    async def give_back_daily(self, key: str, day: date) -> None:
        """Refund a unit whose work never started (the dispatch failed)."""
        await self.pool.execute(
            "UPDATE daily_usage SET count = count - 1 WHERE day = $1 AND key = $2 AND count > 0",
            day, key,
        )

    async def usage(self, day: date) -> dict[str, int]:
        rows = await self.pool.fetch("SELECT key, count FROM daily_usage WHERE day = $1", day)
        return {r["key"]: int(r["count"]) for r in rows}

    # -------------------------------------------------------------- reveals
    async def get_reveal(self, run_id: str) -> Row | None:
        row = await self.pool.fetchrow("SELECT * FROM run_reveals WHERE run_id = $1", run_id)
        return dict(row) if row else None

    async def save_reveal(self, run_id: str, reveal: Row) -> None:
        await self.pool.execute(
            "INSERT INTO run_reveals (run_id, service, file, fault_type, description, diff,"
            " method, attempts) SELECT $1, $2, $3, $4, $5, $6, $7, $8"
            " WHERE EXISTS (SELECT 1 FROM runs WHERE id = $1 AND status = ANY($9::text[]))"
            " ON CONFLICT (run_id) DO NOTHING",
            run_id, reveal["service"], reveal["file"], reveal["fault_type"],
            reveal["description"], reveal["diff"], reveal["method"], int(reveal["attempts"]),
            [s.value for s in TERMINAL],
        )

    # ----------------------------------------------------------------- jobs
    async def insert_job(self, job_id: str, kind: str, payload: dict[str, Any]) -> None:
        await self.pool.execute(
            "INSERT INTO jobs (id, kind, payload) VALUES ($1, $2, $3)", job_id, kind, payload
        )

    async def claim_job(self, job_id: str) -> Row | None:
        row = await self.pool.fetchrow(
            "UPDATE jobs SET status = 'running', started_at = now(), attempts = attempts + 1"
            " WHERE id = (SELECT id FROM jobs WHERE id = $1 AND status = 'queued'"
            " FOR UPDATE SKIP LOCKED) RETURNING *",
            job_id,
        )
        return dict(row) if row else None

    async def claim_next(self) -> Row | None:
        row = await self.pool.fetchrow(
            "UPDATE jobs SET status = 'running', started_at = now(), attempts = attempts + 1"
            " WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at"
            " LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *"
        )
        return dict(row) if row else None

    async def finish_job(self, job_id: str, status: str, error: str | None = None) -> None:
        # Never over a finished row: a job already failed as stale keeps that outcome.
        await self.pool.execute(
            "UPDATE jobs SET status = $2, error = $3, finished_at = now()"
            " WHERE id = $1 AND status IN ('queued', 'running')",
            job_id, status, error[:2000] if error else None,
        )

    async def has_pending_job(self, kind: str, max_age_s: float = JOB_MAX_AGE_S) -> bool:
        """Queued or running, and young enough to still be alive."""
        return bool(await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM jobs WHERE kind = $1 AND "  # noqa: S608
            + _LIVE_JOB.format(age="$2") + ")",
            kind, float(max_age_s),
        ))

    # Stale work. Jobs are failed, never re-run, because they mutate the
    # testbed; what a dead job left behind is unknown, so a reset is owed.
    @staticmethod
    async def _fail_runs_in(conn: Any, run_ids: list[str], now: datetime) -> list[str]:
        ids = sorted({r for r in run_ids if r})
        if not ids:
            return []
        rows = await conn.fetch(
            _FAIL_RUNS, ids, MSG_RUN_STOPPED, now,
            [{"status": RunStatus.FAILED.value, "at": now.isoformat()}],
            _TERMINAL_VALUES, {"outcome": "error"},
        )
        return [r["run_id"] for r in rows]

    async def fail_runs(
        self, run_ids: list[str], now: datetime, *, require_reset: bool = False
    ) -> list[str]:
        """Fail the live ones among ``run_ids`` with the plain "stopped
        unexpectedly" outcome; return those that changed."""
        async with self.pool.acquire() as conn, conn.transaction():
            failed = await self._fail_runs_in(conn, run_ids, now)
            if require_reset:
                await conn.execute("UPDATE sessions SET reset_required = true WHERE id = 1")
            return failed

    async def _fail_jobs(self, sql: str, now: datetime, *args: Any) -> list[Row]:
        """Run a ``RETURNING id, run_id`` job update, then fail those runs."""
        async with self.pool.acquire() as conn, conn.transaction():
            jobs = [dict(r) for r in await conn.fetch(sql, *args)]
            if jobs:
                await self._fail_runs_in(conn, [j["run_id"] for j in jobs], now)
                await conn.execute("UPDATE sessions SET reset_required = true WHERE id = 1")
            return jobs

    async def fail_stale_running(self, now: datetime | None = None) -> list[str]:
        """Local runner boot: every running job belonged to a dead process."""
        jobs = await self._fail_jobs(
            "UPDATE jobs SET status = 'failed', error = 'runner restarted', finished_at = now()"
            " WHERE status = 'running' RETURNING id, payload->>'run_id' AS run_id",
            now or datetime.now(UTC),
        )
        return [j["id"] for j in jobs]

    async def fail_running_job(self, job_id: str, now: datetime) -> bool:
        """Cloud Run retry: the earlier attempt that claimed this job died."""
        jobs = await self._fail_jobs(
            "UPDATE jobs SET status = 'failed', error = 'the runner died mid-job',"
            " finished_at = now() WHERE id = $1 AND status = 'running'"
            " RETURNING id, payload->>'run_id' AS run_id",
            now, job_id,
        )
        return bool(jobs)

    async def fail_stale_work(
        self, now: datetime, *, max_age_s: float = JOB_MAX_AGE_S,
        grace_s: float = ORPHAN_GRACE_S,
    ) -> dict[str, list[str]]:
        """API-side sweep: fail over-age jobs, then live runs no live job is
        working on (the job ended, or was lost, without ending its run)."""
        async with self.pool.acquire() as conn, conn.transaction():
            jobs = await conn.fetch(
                "UPDATE jobs SET status = 'failed', error = 'stale: no progress in time',"
                " finished_at = now() WHERE status IN ('queued', 'running')"
                " AND coalesce(started_at, created_at) < now() - make_interval(secs => $1)"
                " RETURNING id, payload->>'run_id' AS run_id",
                float(max_age_s),
            )
            orphans = await conn.fetch(
                "SELECT r.id FROM runs r WHERE r.status = ANY($1::text[]) AND r.updated_at < $2"
                " AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.payload->>'run_id' = r.id"
                " AND j.status IN ('queued', 'running'))",
                [s.value for s in ACTIVE_WORK], now - timedelta(seconds=grace_s),
            )
            run_ids = [j["run_id"] for j in jobs] + [r["id"] for r in orphans]
            runs = await self._fail_runs_in(conn, run_ids, now)
            if jobs or runs:
                await conn.execute("UPDATE sessions SET reset_required = true WHERE id = 1")
            return {"jobs": [j["id"] for j in jobs], "runs": runs}

    # ------------------------------------------------------------ analytics
    async def analytics_rows(self, limit: int = 1000) -> list[Row]:
        rows = await self.pool.fetch(
            "SELECT r.id, r.testbed_id, r.status, r.created_at, r.ended_at, r.broken_at,"
            " r.detected_at, r.fixed_at, r.status_history, r.model_calls, rv.fault_type,"
            " (SELECT count(*) FROM run_events e WHERE e.run_id = r.id) AS steps,"
            " (SELECT coalesce(jsonb_agg(jsonb_build_object('stage', e.detail->>'stage',"
            " 'at', e.at) ORDER BY e.seq), '[]'::jsonb) FROM run_events e"
            " WHERE e.run_id = r.id AND e.kind = 'stage') AS stage_marks"
            " FROM runs r LEFT JOIN run_reveals rv ON rv.run_id = r.id"
            " ORDER BY r.id DESC LIMIT $1",
            limit,
        )
        return [dict(r) for r in rows]
