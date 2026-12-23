from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from api.fakes import FakeRepo

from aegis.mcp import server

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def repo() -> Iterator[FakeRepo]:
    r = FakeRepo()
    server.use_repo(r)  # type: ignore[arg-type]
    yield r
    server.use_repo(None)


async def test_exactly_three_read_only_tools() -> None:
    names = sorted(t.name for t in await server.server.list_tools())
    assert names == ["get_run", "list_runs", "run_events"]


async def test_tools_read_runs_and_events(repo: FakeRepo) -> None:
    await repo.acquire_session("h", "ses_1", NOW)
    await repo.create_run("ses_1", "run_1", "voting", NOW)
    await repo.add_event("run_1", agent="detect", kind="step", title="t", message="m")
    assert (await server.list_runs())["runs"][0]["id"] == "run_1"
    assert (await server.get_run("run_1"))["status"] == "breaking"
    assert (await server.get_run("run_nope")) == {"error": "no such run"}
    assert (await server.run_events("run_1"))["events"][0]["title"] == "t"
    repo.reveals["run_1"] = {"fault_type": "secret"}
    assert "secret" not in str(await server.get_run("run_1"))
