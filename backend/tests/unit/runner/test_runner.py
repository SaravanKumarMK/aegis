from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from api.conftest import make_settings
from api.fakes import FakeRepo
from fastapi.testclient import TestClient

from aegis.core.signing import Keyring, Verifier, sign
from aegis.persistence import PgRunStore
from aegis.runner import execute
from aegis.runner import job as job_main
from aegis.runner.app import create_runner_app
from aegis.runner.execute import RunnerContext, run_claimed

KR = Keyring.parse("k1:" + "s" * 40)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class StubTestbed:
    def __init__(self) -> None:
        self.resets = 0

    async def reset(self) -> dict[str, Any]:
        self.resets += 1
        return {}

    async def aclose(self) -> None: ...


def context(repo: FakeRepo) -> RunnerContext:
    store = PgRunStore(repo, run_budget=60, daily_cap=400)  # type: ignore[arg-type]
    return RunnerContext(settings=make_settings(), repo=repo, store=store,  # type: ignore[arg-type]
                         testbed=StubTestbed(), llm=None)  # type: ignore[arg-type]


@pytest.fixture
def orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[tuple[str, dict[str, Any], Any]]]:
    """Stubs the orchestrator's ``run_job`` (owned by the agents builder)."""
    calls: list[tuple[str, dict[str, Any], Any]] = []

    async def run_job(kind: str, payload: dict[str, Any], deps: Any) -> None:
        calls.append((kind, payload, deps))
        if payload.get("explode"):
            raise RuntimeError("agent crashed")

    monkeypatch.setattr(execute, "run_job", run_job)
    yield calls


def runner(repo: FakeRepo) -> TestClient:
    return TestClient(create_runner_app(context(repo), Verifier(KR)))


def test_unsigned_dispatch_is_rejected(orchestrator: list[Any]) -> None:
    repo = FakeRepo()
    with runner(repo) as c:
        resp = c.post("/jobs/job_01J00000000000000000000000")
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "UNSIGNED"


def test_replayed_and_forged_dispatches_are_rejected(orchestrator: list[Any]) -> None:
    path = "/jobs/job_01J00000000000000000000000"
    headers = sign(KR, "POST", path, b"")
    with runner(FakeRepo()) as c:
        assert c.post(path, headers=headers).status_code == 202
        replay = c.post(path, headers=headers)
        assert replay.status_code == 401 and replay.json()["error"]["code"] == "REPLAY"
        other = Keyring.parse("k1:" + "t" * 40)
        forged = c.post(path, headers=sign(other, "POST", path, b""))
        assert forged.status_code == 401 and forged.json()["error"]["code"] == "BAD_SIGNATURE"
        moved = c.post("/jobs/job_01J00000000000000000000001", headers=sign(KR, "POST", path,
                                                                             b""))
        assert moved.status_code == 401


def test_signed_dispatch_runs_queued_jobs_in_order(
    orchestrator: list[tuple[str, dict[str, Any], Any]],
) -> None:
    repo = FakeRepo()
    asyncio.run(repo.insert_job("job_a", "investigate", {"run_id": "run_1"}))
    asyncio.run(repo.insert_job("job_b", "apply", {"run_id": "run_1"}))
    path = "/jobs/job_01J00000000000000000000000"
    with runner(repo) as c:
        assert c.post(path, headers=sign(KR, "POST", path, b"")).status_code == 202
        for _ in range(100):
            if all(j["status"] == "done" for j in repo.jobs.values()):
                break
            asyncio.run(asyncio.sleep(0.02))
    assert [k for k, _, _ in orchestrator] == ["investigate", "apply"]
    deps = orchestrator[0][2]
    assert (deps.llm, deps.max_fix_attempts) == (None, 3)
    assert deps.store is not None and deps.testbed is not None


async def test_a_crashing_job_fails_the_job_and_the_run(
    orchestrator: list[Any],
) -> None:
    repo = FakeRepo()
    await repo.acquire_session("h", "ses_1", NOW)
    await repo.create_run("ses_1", "run_1", "voting", NOW)
    await repo.insert_job("job_1", "investigate", {"run_id": "run_1", "explode": True})
    job = await repo.claim_job("job_1")
    assert await run_claimed(job, context(repo)) is False  # type: ignore[arg-type]
    assert repo.jobs["job_1"]["status"] == "failed"
    assert repo.runs["run_1"]["status"] == "failed"


async def test_unknown_job_kind_fails() -> None:
    repo = FakeRepo()
    await repo.insert_job("job_1", "rm -rf", {})
    assert await run_claimed(await repo.claim_job("job_1"), context(repo)) is False  # type: ignore[arg-type]


async def test_reset_job_cancels_the_run_resets_and_ends_the_session() -> None:
    repo = FakeRepo()
    await repo.acquire_session("h", "ses_1", NOW)
    await repo.create_run("ses_1", "run_1", "voting", NOW)
    await repo.insert_job("job_1", "reset", {"session_id": "ses_1", "end_session": True})
    ctx = context(repo)
    assert await run_claimed(await repo.claim_job("job_1"), ctx) is True  # type: ignore[arg-type]
    assert ctx.testbed.resets == 1  # type: ignore[attr-defined]
    assert repo.runs["run_1"]["status"] == "cancelled"
    assert repo.session["session_id"] is None


async def test_restore_after_reject_keeps_the_run_pointer() -> None:
    repo = FakeRepo()
    await repo.acquire_session("h", "ses_1", NOW)
    await repo.create_run("ses_1", "run_1", "voting", NOW)
    repo.runs["run_1"]["status"] = "rejected"
    await repo.insert_job("job_1", "reset", {"session_id": "ses_1", "end_session": False,
                                             "keep_run": True})
    assert await run_claimed(await repo.claim_job("job_1"), context(repo))  # type: ignore[arg-type]
    assert repo.session["current_run_id"] == "run_1"
    assert repo.runs["run_1"]["status"] == "rejected"


async def test_reset_for_an_old_session_leaves_the_new_holder_alone() -> None:
    repo = FakeRepo()
    await repo.acquire_session("h2", "ses_new", NOW)
    await repo.insert_job("job_1", "reset", {"session_id": "ses_old", "end_session": True})
    await run_claimed(await repo.claim_job("job_1"), context(repo))  # type: ignore[arg-type]
    assert repo.session["session_id"] == "ses_new"


async def test_boot_fails_jobs_left_running() -> None:
    repo = FakeRepo()
    await repo.insert_job("job_1", "apply", {})
    await repo.claim_job("job_1")
    assert await repo.fail_stale_running() == ["job_1"]


async def test_job_entry_point_needs_a_job_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AEGIS_JOB_ID", raising=False)
    assert await job_main.main() == 2
