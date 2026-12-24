"""Fakes for the testbed agent: no Docker, no network, real source trees.

The vendored testbeds are used as the image's pristine sources, copied into a
temporary work root, so path, breaker and patch tests run against the real
files the agents will see.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from aegis.contracts.testbed import JobStatus, ProbeResult, ProbeStep
from aegis.testbed import catalog
from aegis.testbed.config import AgentSettings
from aegis.testbed.docker_ops import CmdResult, ContainerInfo
from aegis.testbed.probes import ProbeTarget
from aegis.testbed.service import TestbedAgent

REPO = Path(__file__).resolve().parents[4]
SOURCES = REPO / "testbeds"


def _load(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return {}
    return data if isinstance(data, dict) else {}


class FakeDocker:
    """Records every call; containers exist for projects that were brought up."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.up_projects: dict[str, set[str]] = {}
        self.build_fails: set[str] = set()
        self.exec_output = "a"
        self.networks: set[str] = set()
        self.connected: list[str] = []
        # Extra networks per service, read from the compose file that started it.
        self.service_networks: dict[str, list[str]] = {}

    async def compose(
        self, project: str, files: Sequence[Path], args: Sequence[str], *, timeout_s: float
    ) -> CmdResult:
        self.calls.append(("compose", project, *[str(f) for f in files], *args))
        verb = args[0]
        if verb == "build" and any(a in self.build_fails for a in args[1:]):
            return CmdResult(1, "error: build failed")
        cfg = _load(files[0]) if files else {}
        defined = list((cfg.get("services") or {}).keys())
        if verb == "up":
            names = [a for a in args[1:] if not a.startswith("-")] or defined
            if not names:
                names = ["vote", "result", "db", "frontend"]
            nets = [v.get("name", k) for k, v in (cfg.get("networks") or {}).items()
                    if isinstance(v, dict)]
            for n in names:
                self.service_networks[n] = nets
            self.up_projects.setdefault(project, set()).update(names)
        if verb == "rm":
            # Like compose: only the services the given file defines.
            self.up_projects.get(project, set()).difference_update(defined)
        if verb == "down":
            self.up_projects.pop(project, None)
        return CmdResult(0, "ok")

    async def cli(self, args: Sequence[str], *, timeout_s: float) -> CmdResult:
        self.calls.append(("cli", *args))
        return CmdResult(0, "ok")

    async def containers(self, project: str) -> list[ContainerInfo]:
        return [
            ContainerInfo(id=f"{project}-{name}", service=name, state="running", health="none",
                          restarts=0, ips={project: "10.9.0.2", "aegis-edge": "10.8.0.2",
                                           **dict.fromkeys(self.service_networks.get(name, []),
                                                           "10.7.0.2")})
            for name in sorted(self.up_projects.get(project, set()))
        ]

    async def logs(self, container_id: str, tail: int) -> str:
        return "\n".join(f"line {i} of {container_id}" for i in range(tail))

    async def stats(self, container_id: str) -> tuple[float | None, float | None]:
        return 1.5, 42.0

    async def exec(self, container_id: str, cmd: list[str], *, timeout_s: float) -> CmdResult:
        self.calls.append(("exec", container_id, *cmd))
        return CmdResult(0, self.exec_output)

    async def ensure_network(self, name: str) -> None:
        self.networks.add(name)

    async def connect_self(self, network: str) -> None:
        self.connected.append(network)

    async def disconnect_self(self, network: str) -> None:
        self.connected.remove(network)


def probe_result(ok: bool, failed: str = "cast a vote") -> ProbeResult:
    steps = [ProbeStep(name="vote page loads", ok=True, status=200, latency_ms=3.0)]
    if not ok:
        steps.append(ProbeStep(name=failed, ok=False, status=500, latency_ms=4.0,
                               detail="HTTP 500"))
    return ProbeResult(ok=ok, at=time.time(), steps=steps)


class SourceAwareProbe:
    """The journey passes exactly when every breakable service's live source
    equals pristine: any real mutation 'breaks the app'."""

    def __init__(self) -> None:
        self.agent: TestbedAgent | None = None
        self.targets: list[ProbeTarget] = []

    async def __call__(self, testbed_id: str, target: ProbeTarget) -> ProbeResult:
        assert self.agent is not None
        self.targets.append(target)
        spec = catalog.TESTBEDS[testbed_id]
        ok = all(
            self.agent.ws.dir_matches_pristine(testbed_id, s.source_dir)
            for s in spec.breakable if s.source_dir
        )
        return probe_result(ok)


async def no_sleep(_: float) -> None:
    await asyncio.sleep(0)


@pytest.fixture(scope="session")
def voting_sources(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Only the voting app: copying Online Boutique per test costs seconds on
    Windows, and no agent-level test needs it (breaker and mutation tests read
    the real boutique sources directly)."""
    root = tmp_path_factory.mktemp("sources")
    shutil.copytree(SOURCES / "voting-app", root / "voting-app")
    return root


@pytest.fixture
def settings(tmp_path: Path, voting_sources: Path) -> AgentSettings:
    return AgentSettings(sources_root=voting_sources, work_root=tmp_path / "work",
                         vault_root=tmp_path / "vault", probe_interval_s=3600,
                         agent_container="agent-under-test")


@pytest.fixture
def docker() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
async def agent(settings: AgentSettings, docker: FakeDocker) -> Any:
    probe = SourceAwareProbe()
    a = TestbedAgent(settings, docker, probe_fn=probe, sleep=no_sleep)
    probe.agent = a
    await a.startup()
    yield a
    await a.shutdown()


async def wait_job(agent: TestbedAgent, job_id: str, timeout_s: float = 30) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = agent.jobs.get(job_id)
        if job.status is not JobStatus.RUNNING:
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish")


async def started(agent: TestbedAgent, testbed_id: str = "voting") -> None:
    job = await wait_job(agent, agent.start(testbed_id))
    assert job.status is JobStatus.DONE, job.error
