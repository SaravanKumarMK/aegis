"""Isolation guarantees of aegis.md section 4.

The agents' source tree has no git history, no original copy and no diff; the
breaker's record is unreachable through every source endpoint; reveal is
refused until the run is closed; and nothing an agent can read (job result,
state, logs) names the broken location.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import structlog
from tb_fakes import SOURCES, started, wait_job

from aegis.contracts.testbed import BreakRequest, JobStatus, SearchRequest
from aegis.core.errors import NotFoundError
from aegis.testbed import catalog
from aegis.testbed.service import TestbedAgent, WrongPhase
from aegis.testbed.vault import RevealRefused
from aegis.testbed.workspace import PathRejected, Workspace, check_relpath


@pytest.mark.parametrize("rel", [
    "../voting/vote/app.py", "vote/../../x", "/etc/passwd", "C:/Windows/win.ini",
    "vote\\app.py", ".git/config", "vote/.env", ".dockerignore", "vote/app.py.orig",
    "vote/app.py.rej", "vote/app.py.bak", "vote/app.py~", "vote/./app.py", "",
    "vote/app.py\x00", "a/" * 200,
])
def test_check_relpath_rejects(rel: str) -> None:
    with pytest.raises(PathRejected):
        check_relpath(rel)


async def test_tree_has_no_git_originals_or_dotfiles(agent: TestbedAgent) -> None:
    await started(agent)
    live = agent.ws.live("voting")
    (live / ".git").mkdir()
    (live / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (live / "vote" / "app.py.orig").write_text("original\n")
    (live / "vote" / ".secret").write_text("x\n")
    files = agent.tree(None).files
    assert "vote/app.py" in files
    for f in files:
        parts = f.split("/")
        assert not any(p.startswith(".") for p in parts), f
        assert not f.endswith((".orig", ".rej", ".bak", "~")), f
    for bad in (".git/HEAD", "vote/app.py.orig", "vote/.secret"):
        with pytest.raises(PathRejected):
            agent.file(bad, 1, None)
    assert agent.search(SearchRequest(pattern="refs/heads")).matches == []


def test_workspace_drops_git_from_the_image_sources(tmp_path: Path) -> None:
    src = tmp_path / "src" / "voting-app"
    (src / "vote").mkdir(parents=True)
    (src / "vote" / "app.py").write_text("print('x')\n")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("x")
    ws = Workspace(tmp_path / "src", tmp_path / "work")
    ws.init({"voting": "voting-app"})
    assert not (ws.pristine("voting") / ".git").exists()
    assert not (ws.live("voting") / ".git").exists()


def test_repo_testbeds_carry_no_git_history() -> None:
    assert not list(SOURCES.rglob(".git"))


async def test_symlink_out_of_the_tree_is_refused(agent: TestbedAgent, tmp_path: Path) -> None:
    await started(agent)
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    link = agent.ws.live("voting") / "vote" / "link.py"
    try:
        os.symlink(secret, link)
    except OSError:
        pytest.skip("symlinks need privileges on this host")
    with pytest.raises(PathRejected):
        agent.file("vote/link.py", 1, None)
    assert "vote/link.py" not in agent.tree(None).files


async def _broken(agent: TestbedAgent, run_id: str = "run1") -> dict[str, object]:
    await started(agent)
    with structlog.testing.capture_logs() as logs:
        job = await wait_job(agent, agent.break_(BreakRequest(run_id=run_id, allow_llm=False)))
    assert job.status is JobStatus.DONE, job.error
    return {"job": job, "logs": logs, "record": json.loads(
        (agent.vault.root / f"{run_id}.json").read_text())}


async def test_vault_is_unreachable_through_every_source_endpoint(agent: TestbedAgent) -> None:
    out = await _broken(agent)
    vault_file = agent.vault.root / "run1.json"
    attempts = [
        "../../vault/run1.json", "../vault/run1.json", str(vault_file),
        vault_file.as_posix(), "../../../vault/run1.json",
    ]
    for rel in attempts:
        with pytest.raises((PathRejected, NotFoundError)):
            agent.file(rel, 1, None)
    with pytest.raises(NotFoundError):
        agent.tree("../vault")
    all_files = agent.tree(None).files
    assert not any("run1" in f or f.endswith(".json") and "vault" in f for f in all_files)
    # The diff text exists only in the vault: no source file contains it.
    record = out["record"]
    assert isinstance(record, dict)
    marker = '"fault_type"'
    assert agent.search(SearchRequest(pattern=marker)).matches == []


async def test_reveal_is_refused_until_close(agent: TestbedAgent) -> None:
    await _broken(agent)
    with pytest.raises(RevealRefused):
        agent.reveal("run1")
    assert agent.close("run1") == {"closed": True}
    reveal = agent.reveal("run1")
    assert reveal.method == "mutation"
    assert reveal.diff.startswith("--- a/")


async def test_break_result_state_and_logs_name_no_location(agent: TestbedAgent) -> None:
    out = await _broken(agent)
    job, logs, record = out["job"], out["logs"], out["record"]
    assert isinstance(record, dict)
    assert job.result == {"broken": True, "attempts": record["attempts"]}  # type: ignore[union-attr]
    service, path = str(record["service"]), str(record["file"])
    state = (await agent.state()).model_dump_json()
    texts = [json.dumps(logs), job.model_dump_json(), state]  # type: ignore[union-attr]
    for text in texts:
        assert path not in text
        assert path.rsplit("/", 1)[-1] not in text
        assert str(record["diff"])[:40] not in text
    # Service names do appear in state (they are the deployment), but never
    # in the job, the logs, or a progress step written during the break.
    assert service not in json.dumps(logs)
    assert service not in json.dumps(job.result) and job.error is None  # type: ignore[union-attr]
    assert all(service not in p.step for p in (await agent.state()).progress
               if p.step.startswith("break"))
    # The live file now differs from pristine and no backup sits beside it.
    live = agent.ws.live("voting") / path
    assert live.read_text() != (agent.ws.pristine("voting") / path).read_text()
    assert [p.name for p in live.parent.iterdir() if p.name.startswith(live.name)] == [live.name]


async def test_a_run_can_only_be_broken_once(agent: TestbedAgent) -> None:
    await _broken(agent)
    agent.phase = agent.phase.RUNNING
    with pytest.raises(WrongPhase):
        agent.break_(BreakRequest(run_id="run1", allow_llm=False))


async def test_reset_restores_pristine_and_clears_vault(agent: TestbedAgent) -> None:
    out = await _broken(agent)
    record = out["record"]
    assert isinstance(record, dict)
    job = await wait_job(agent, agent.reset())
    assert job.status is JobStatus.DONE
    assert not list(agent.vault.root.glob("*.json"))
    path = str(record["file"])
    assert (agent.ws.live("voting") / path).read_text() == (
        agent.ws.pristine("voting") / path).read_text()
    assert agent.active is None


def test_agents_package_never_imports_the_testbed_package() -> None:
    agents = Path(catalog.__file__).parents[1] / "agents"
    if not agents.is_dir():
        pytest.skip("agents package not built yet")
    for py in agents.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert "aegis.testbed" not in text, py
