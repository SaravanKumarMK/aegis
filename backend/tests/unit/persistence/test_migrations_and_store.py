from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from aegis.contracts.testbed import Sample, Samples
from aegis.core.clock import FrozenClock
from aegis.core.errors import ConfigError, NotFoundError, TimeoutExceeded
from aegis.persistence import PgRunStore
from aegis.persistence.db import BoundedPool, _migration_files, checksum, dumps, migrate


def test_migrations_ship_with_the_package_in_order() -> None:
    files = _migration_files()
    assert files[0][0] == "001_init.sql"
    assert [f for f, _ in files] == sorted(f for f, _ in files)
    sql = files[0][1]
    for table in ("sessions", "runs", "run_events", "probe_samples", "jobs", "daily_usage",
                  "run_reveals"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql


def test_checksum_ignores_line_endings_only() -> None:
    assert checksum("a\r\nb") == checksum("a\nb")
    assert checksum("a\nb") != checksum("a\nc")


def test_json_encoder_handles_models_and_times() -> None:
    out = dumps({"s": Sample(at=1.0, ok=True, latency_ms=2.0),
                 "t": datetime(2026, 1, 1, tzinfo=UTC)})
    assert '"latency_ms": 2.0' in out and "2026-01-01T00:00:00+00:00" in out


class _Conn:
    def __init__(self, applied: dict[str, str]) -> None:
        self.applied = applied
        self.executed: list[str] = []

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append(sql)
        if sql.startswith("INSERT INTO schema_migrations"):
            self.applied[args[0]] = args[1]

    async def fetch(self, _sql: str) -> list[dict[str, str]]:
        return [{"version": k, "checksum": v} for k, v in self.applied.items()]

    def transaction(self) -> Any:
        class _Tx:
            async def __aenter__(self) -> None: ...
            async def __aexit__(self, *_: object) -> None: ...
        return _Tx()


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def acquire(self) -> Any:
        conn = self.conn

        class _Ctx:
            async def __aenter__(self) -> _Conn:
                return conn

            async def __aexit__(self, *_: object) -> None: ...
        return _Ctx()


async def test_migrate_applies_once_and_refuses_drift() -> None:
    conn = _Conn({})
    files = [("001_a.sql", "CREATE TABLE a ();")]
    assert await migrate(_Pool(conn), files) == ["001_a.sql"]
    assert await migrate(_Pool(conn), files) == []
    with pytest.raises(ConfigError) as info:
        await migrate(_Pool(conn), [("001_a.sql", "CREATE TABLE b ();")])
    assert info.value.code == "MIGRATION_DRIFT"
    assert "SELECT pg_advisory_unlock($1)" in conn.executed[-1]  # lock released on error


class _Repo:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def get_run(self, run_id: str) -> None:
        return None

    async def transition(self, run_id: str, status: str, now: datetime, **f: Any) -> None:
        self.calls.append(("transition", (run_id, status, now, f)))

    async def count_model_call(self, run_id: str, **kw: Any) -> int:
        self.calls.append(("count", kw))
        return 1

    async def add_samples(self, run_id: str, samples: list[dict[str, Any]]) -> None:
        self.calls.append(("samples", samples))


async def test_runstore_passes_budgets_and_clock() -> None:
    repo, clock = _Repo(), FrozenClock()
    store = PgRunStore(repo, run_budget=60, daily_cap=400, clock=clock)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError):
        await store.get_run("run_x")
    await store.set_status("run_x", "broken", error="e")
    assert repo.calls[0] == ("transition", ("run_x", "broken", clock.now(), {"error": "e"}))
    await store.count_model_call("run_x")
    assert repo.calls[1] == ("count", {"run_budget": 60, "daily_cap": 400,
                                       "day": clock.now().date()})
    await store.add_samples("run_x", Samples(samples=[Sample(at=1.0, ok=False, latency_ms=3)]))
    assert repo.calls[2][1][0]["ok"] is False


class _RawPool:
    """Stands in for asyncpg's pool: records each acquire's timeout."""

    def __init__(self, free: bool) -> None:
        self.free = free
        self.timeouts: list[float | None] = []
        self.released = 0

    async def acquire(self, timeout: float | None = None) -> Any:  # noqa: ASYNC109 - asyncpg API
        self.timeouts.append(timeout)
        if not self.free:
            raise TimeoutError
        conn = _Conn({})

        async def fetchval(sql: str, *args: Any) -> int:
            return 1

        conn.fetchval = fetchval  # type: ignore[attr-defined]
        return conn

    async def release(self, conn: Any) -> None:
        self.released += 1


async def test_every_pool_acquire_has_a_deadline() -> None:
    raw = _RawPool(free=True)
    pool = BoundedPool(raw, acquire_timeout_s=2.5)
    assert await pool.fetchval("SELECT 1") == 1
    async with pool.acquire():
        pass
    assert raw.timeouts == [2.5, 2.5] and raw.released == 2

    busy = BoundedPool(_RawPool(free=False), acquire_timeout_s=0.1)
    with pytest.raises(TimeoutExceeded) as info:
        await busy.execute("SELECT 1")
    assert info.value.code == "DB_POOL_TIMEOUT"
