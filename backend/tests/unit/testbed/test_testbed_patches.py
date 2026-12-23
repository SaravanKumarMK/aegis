"""Patch restrictions (aegis.md section 6) and the test/apply/rollback paths."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from tb_fakes import FakeDocker, started, wait_job

from aegis.contracts.testbed import Edit, JobStatus, PatchRequest, Phase, RollbackRequest
from aegis.core.errors import NotFoundError
from aegis.testbed.patches import PatchRejected, prepare
from aegis.testbed.service import Busy, TestbedAgent, WrongPhase
from aegis.testbed.workspace import PathRejected

GOOD = Edit(path="vote/app.py", search="option_a = os.getenv('OPTION_A', \"Cats\")",
            replace="option_a = os.getenv('OPTION_A', \"Lions\")")


@pytest.mark.parametrize("edit,exc", [
    (Edit(path="../voting-app/vote/app.py", search="x", replace="y"), PathRejected),
    (Edit(path="/work/live/voting/vote/app.py", search="x", replace="y"), PathRejected),
    (Edit(path="vote/Dockerfile", search="FROM", replace="FROM"), PatchRejected),
    (Edit(path="aegis/compose.yaml", search="vote", replace="x"), PatchRejected),
    (Edit(path="result/package-lock.json", search="a", replace="b"), PatchRejected),
    (Edit(path="result/package.json", search="a", replace="b"), PatchRejected),
    (Edit(path="worker/Worker.csproj", search="a", replace="b"), PatchRejected),
    (Edit(path="vote/requirements.txt", search="Flask", replace="x"), PatchRejected),
    (Edit(path="vote/.env", search="a", replace="b"), PathRejected),
    (Edit(path="healthchecks/redis.sh", search="ping", replace="x"), PatchRejected),
    (Edit(path="vote/app.py", search="redis", replace="x"), PatchRejected),  # ambiguous
    (Edit(path="vote/app.py", search="no such text anywhere", replace="x"), PatchRejected),
    (Edit(path="vote/app.py", search="import os", replace="import os"), PatchRejected),  # no-op
    (Edit(path="vote/missing.py", search="a", replace="b"), NotFoundError),
])
async def test_prepare_refuses(agent: TestbedAgent, edit: Edit, exc: type[Exception]) -> None:
    await started(agent)
    with pytest.raises(exc):
        prepare(agent.active, agent.ws, [edit])  # type: ignore[arg-type]


async def test_patch_from_another_testbed_is_outside(agent: TestbedAgent) -> None:
    await started(agent)
    with pytest.raises((PatchRejected, PathRejected, NotFoundError)):
        prepare(agent.active, agent.ws,  # type: ignore[arg-type]
                [Edit(path="src/frontend/main.go", search="package", replace="x")])


async def test_prepare_accepts_and_renders_a_diff(agent: TestbedAgent) -> None:
    await started(agent)
    patch = prepare(agent.active, agent.ws, [GOOD])  # type: ignore[arg-type]
    assert patch.services == ["vote"]
    assert "-option_a = os.getenv('OPTION_A', \"Cats\")" in patch.diff
    assert "+option_a = os.getenv('OPTION_A', \"Lions\")" in patch.diff


async def test_patch_test_runs_an_isolated_candidate_and_tears_it_down(
    agent: TestbedAgent, docker: FakeDocker
) -> None:
    await started(agent)
    configs: list[dict[str, Any]] = []
    original = docker.compose

    async def capture(project: str, files: Any, args: Any, *, timeout_s: float) -> Any:
        if project.startswith("aegis-cand-") and args[0] == "build":
            configs.append(yaml.safe_load(files[0].read_text()))
        return await original(project, files, args, timeout_s=timeout_s)

    docker.compose = capture  # type: ignore[method-assign]
    job = await wait_job(agent, agent.patch_test(PatchRequest(run_id="r1", edits=[GOOD])))
    assert job.status is JobStatus.DONE, job.error
    cfg = configs[0]
    assert cfg["networks"] == {"cand": {"name": cfg["name"], "internal": True}}
    for name, svc in cfg["services"].items():
        assert "ports" not in svc and "volumes" not in svc, name
        assert svc["networks"] == {"cand": {}}
        assert svc["mem_limit"] and svc["cpus"] <= 0.5
        env = svc.get("environment") or {}
        assert not any(k.startswith("AEGIS") for k in env)
    assert cfg["services"]["vote"]["build"]["context"].endswith("vote")
    assert "build" not in cfg["services"]["result"]
    # The live tree is untouched by a test.
    assert "Lions" not in agent.ws.read_text("voting", "vote/app.py")
    project = cfg["name"]
    assert any(c[:3] == ("compose", project, c[2]) and "down" in c for c in docker.calls)
    assert docker.connected == []  # detached again
    assert not (agent.ws.scratch_root / job.job_id).exists()
    assert job.result["ok"] is True and job.result["tests"][0]["detail"].startswith("skipped")


async def test_apply_then_rollback(agent: TestbedAgent) -> None:
    await started(agent)
    job = await wait_job(agent, agent.patch_apply(PatchRequest(run_id="r1", edits=[GOOD])))
    assert job.status is JobStatus.DONE, job.error
    assert "Lions" in agent.ws.read_text("voting", "vote/app.py")
    # SourceAwareProbe: a changed tree "breaks" the journey, so apply is not ok.
    assert job.result["ok"] is False and agent.phase is Phase.BROKEN
    job = await wait_job(agent, agent.rollback(RollbackRequest(run_id="r1")))
    assert job.status is JobStatus.DONE, job.error
    assert "Lions" not in agent.ws.read_text("voting", "vote/app.py")
    assert job.result["rolled_back"] is True and agent.phase is Phase.RUNNING


async def test_rollback_without_apply_is_404(agent: TestbedAgent) -> None:
    await started(agent)
    with pytest.raises(NotFoundError):
        agent.rollback(RollbackRequest(run_id="never"))


async def test_one_testbed_and_one_mutation_at_a_time(agent: TestbedAgent) -> None:
    job_id = agent.start("voting")
    with pytest.raises(Busy):
        agent.start("boutique")
    await wait_job(agent, job_id)
    with pytest.raises(WrongPhase):
        agent.start("boutique")
    agent.patch_apply(PatchRequest(run_id="r1", edits=[GOOD]))
    with pytest.raises(Busy):
        agent.reset()


async def test_start_reports_real_progress_steps(agent: TestbedAgent) -> None:
    await started(agent)
    steps = [p.step for p in agent.progress]
    assert steps[0] == "pulling images"
    assert steps[1:4] == ["building vote", "building result", "building worker"]
    assert "starting redis" in steps and steps[-2:] == ["waiting for healthy", "first probe"]
    assert all(p.status == "done" for p in agent.progress)


async def test_break_needs_a_running_testbed(agent: TestbedAgent) -> None:
    from aegis.contracts.testbed import BreakRequest

    with pytest.raises(WrongPhase):
        agent.break_(BreakRequest(run_id="r1", allow_llm=False))


async def test_logs_are_capped_and_scoped(agent: TestbedAgent) -> None:
    await started(agent)
    logs = await agent.logs("vote", 10_000)
    assert len(logs.lines) == 400
    with pytest.raises(NotFoundError):
        await agent.logs("aegis-testbed-agent", 10)
