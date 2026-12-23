"""The SQL guards, against a real Postgres. Skipped when none is reachable.

    docker run -d --name aegis-it-pg-cp -p 55499:5432 -e POSTGRES_PASSWORD=test \\
        pgvector/pgvector:pg16
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from aegis.core.errors import ConfigError, DomainError
from aegis.llm.base import ModelBudgetExhausted
from aegis.persistence import PgRunStore, Repo, create_pool, migrate
from aegis.persistence.db import _migration_files

pytestmark = pytest.mark.integration

DSN = os.environ.get("AEGIS_IT_DATABASE_URL", "postgresql://postgres:test@localhost:55499/postgres")
T0 = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
IDLE = timedelta(seconds=900)


@pytest.fixture
async def pool() -> AsyncIterator[Any]:
    try:
        p = await create_pool(DSN, max_size=10)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Postgres at {DSN}: {type(exc).__name__}")
    async with p.acquire() as conn:
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    await migrate(p)
    yield p
    await p.close()


@pytest.fixture
def repo(pool: Any) -> Repo:
    return Repo(pool)


async def _run(repo: Repo, run_id: str = "run_1") -> None:
    assert await repo.acquire_session("hash1", "ses_1", T0)
    await repo.create_run("ses_1", run_id, "voting", T0)


async def test_migrations_are_idempotent_and_refuse_drift(pool: Any) -> None:
    assert await migrate(pool) == []
    edited = [(name, sql + "\n-- edited") for name, sql in _migration_files()]
    with pytest.raises(ConfigError) as info:
        await migrate(pool, edited)
    assert info.value.code == "MIGRATION_DRIFT"
    assert await pool.fetchval("SELECT count(*) FROM pg_extension WHERE extname = 'vector'") == 1


async def test_only_one_session_can_hold_even_under_a_race(repo: Repo) -> None:
    results = await asyncio.gather(*(repo.acquire_session(f"h{i}", f"ses_{i}", T0)
                                     for i in range(8)))
    assert sum(results) == 1
    winner = (await repo.get_session())["token_hash"]
    assert await repo.touch_session(winner, T0 + timedelta(seconds=10), T0 - IDLE)
    assert await repo.touch_session("h-wrong", T0, T0 - IDLE) is None


async def test_idle_expiry_clears_once_and_returns_the_old_holder(repo: Repo) -> None:
    await _run(repo)
    assert await repo.expire_idle(T0 - timedelta(seconds=1)) is None  # still fresh
    later = T0 + timedelta(seconds=901)
    olds = await asyncio.gather(*(repo.expire_idle(later - IDLE) for _ in range(5)))
    found = [o for o in olds if o]
    assert found == [{"session_id": "ses_1", "current_run_id": "run_1"}]
    assert await repo.touch_session("hash1", later, later - IDLE) is None
    assert await repo.acquire_session("hash2", "ses_2", later)


async def test_one_active_run_per_session(repo: Repo) -> None:
    await _run(repo)
    with pytest.raises(DomainError) as info:
        await repo.create_run("ses_1", "run_2", "voting", T0)
    assert info.value.code == "RUN_ACTIVE"
    with pytest.raises(DomainError):
        await repo.create_run("ses_other", "run_3", "voting", T0)


async def test_guarded_transitions_and_markers(repo: Repo) -> None:
    await _run(repo)
    with pytest.raises(DomainError) as info:
        await repo.transition("run_1", "fixed", T0)
    assert info.value.code == "ILLEGAL_TRANSITION"
    t = T0
    for status in ("broken", "detecting", "investigating", "diagnosing", "fixing", "testing",
                   "awaiting_approval"):
        t += timedelta(seconds=5)
        row = await repo.transition("run_1", status, t)
    assert row["broken_at"] == T0 + timedelta(seconds=5)
    assert row["detected_at"] == T0 + timedelta(seconds=15)
    with pytest.raises(DomainError) as info:
        await repo.transition("run_1", "rejected", t, expect=frozenset({"testing"}))
    assert info.value.code == "WRONG_STATUS"
    approve = await asyncio.gather(
        *(repo.transition("run_1", "applying", t, expect=frozenset({"awaiting_approval"}))
          for _ in range(4)), return_exceptions=True)
    assert sum(not isinstance(r, Exception) for r in approve) == 1  # one approve wins
    row = await repo.transition("run_1", "investigating", t, attempt=2,
                                learnings=[{"attempt": 1, "tried": "x"}])
    assert row["attempt"] == 2 and row["learnings"] == [{"attempt": 1, "tried": "x"}]
    row = await repo.transition("run_1", "failed", t, outcome="fix_failed", error="why")
    assert row["ended_at"] == t and [h["status"] for h in row["status_history"]][-1] == "failed"
    with pytest.raises(ValueError):
        await repo.transition("run_1", "failed", t, nonsense=1)


async def test_model_call_caps_refuse_once_spent_and_roll_back(repo: Repo) -> None:
    await _run(repo)
    store = PgRunStore(repo, run_budget=2, daily_cap=3)
    assert [await store.count_model_call("run_1") for _ in range(2)] == [1, 2]
    with pytest.raises(ModelBudgetExhausted):
        await store.count_model_call("run_1")  # run budget
    day = datetime.now(UTC).date()
    assert (await repo.usage(day))["model_calls"] == 2  # refused call was rolled back
    await repo.transition("run_1", "failed", T0)
    await repo.clear_current_run("ses_1")
    await repo.create_run("ses_1", "run_2", "voting", T0)
    assert await store.count_model_call("run_2") == 1
    with pytest.raises(ModelBudgetExhausted):
        await store.count_model_call("run_2")  # daily cap of 3


async def test_daily_demo_cap(repo: Repo) -> None:
    day = T0.date()
    assert [await repo.take_daily("demos", 2, day) for _ in range(3)] == [True, True, False]
    assert not await repo.take_daily("demos", 0, day + timedelta(days=1))
    assert await repo.take_daily("demos", 2, day + timedelta(days=1))


async def test_jobs_are_claimed_exactly_once(repo: Repo) -> None:
    for i in range(5):
        await repo.insert_job(f"job_{i}", "investigate", {"run_id": f"run_{i}"})
    claimed = await asyncio.gather(*(repo.claim_next() for _ in range(10)))
    ids = [c["id"] for c in claimed if c]
    assert sorted(ids) == [f"job_{i}" for i in range(5)]
    assert await repo.claim_job("job_0") is None
    assert await repo.has_pending_job("investigate")
    assert sorted(await repo.fail_stale_running()) == sorted(ids)
    assert not await repo.has_pending_job("investigate")


async def test_events_samples_reveals_and_analytics(repo: Repo) -> None:
    await _run(repo)
    seqs = await asyncio.gather(*(repo.add_event("run_1", agent="detect", kind="stage",
                                                 title=f"t{i}", message="m",
                                                 detail={"stage": "detect"})
                                  for i in range(6)))
    assert sorted(seqs) == [1, 2, 3, 4, 5, 6]
    assert len(await repo.list_events("run_1", after=4)) == 2
    assert len(await repo.list_events("run_1", kind="step")) == 0
    assert (await repo.search_events(q="t3"))[0]["title"] == "t3"
    await repo.add_samples("run_1", [{"at": 1.0, "ok": False, "latency_ms": 2.0,
                                      "failed": ["Cast a vote"]}] * 2)
    assert (await repo.list_samples("run_1"))[0]["failed"] == ["Cast a vote"]

    reveal = {"service": "vote", "file": "vote/app.py", "fault_type": "off_by_one",
              "description": "d", "diff": "-", "method": "llm", "attempts": 1}
    await repo.save_reveal("run_1", reveal)
    assert await repo.get_reveal("run_1") is None  # not while the run is live
    await repo.transition("run_1", "failed", T0)
    await repo.save_reveal("run_1", reveal)
    assert (await repo.get_reveal("run_1"))["fault_type"] == "off_by_one"
    (row,) = await repo.analytics_rows()
    assert row["fault_type"] == "off_by_one" and row["steps"] == 6
    assert len(row["stage_marks"]) == 6 and row["stage_marks"][0]["stage"] == "detect"
    datetime.fromisoformat(row["stage_marks"][0]["at"])
    assert (await repo.list_runs(q="run_1"))[0]["id"] == "run_1"
