"""Real Docker tests for the testbed agent (``pytest -m docker``).

Builds the agent image, runs it with the Docker socket mounted on network
``aegis-edge``, and drives it only through signed HTTP requests: start a
testbed, probe passes, break it (mutation path, no model key), probe fails,
reset, start, probe passes. Memory and startup time are printed so they can be
recorded in testbeds/MEASUREMENTS.md.

Slow: a cold voting run builds three images; a boutique break may compile a
Go, Java or C# service. Run one testbed with ``-k voting`` or ``-k boutique``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from aegis.core.signing import Keyring, sign

pytestmark = pytest.mark.docker

REPO = Path(__file__).resolve().parents[3]
IMAGE = "aegis-testbed-agent:docker-test"
NAME = "aegis-testbed-agent-docker-test"
PORT = 18012
KEYS = "dt:" + "d" * 40
EDGE = "aegis-edge"
_UNITS = {"B": 1 / 1048576, "KiB": 1 / 1024, "kB": 1 / 1000, "MiB": 1.0, "MB": 1.0,
          "GiB": 1024.0, "GB": 1000.0}


def _docker(*args: str, check: bool = True, timeout: float = 1800) -> str:
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    out = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                         env=env, check=False)
    if check and out.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)}: {out.stderr[-2000:]}")
    return out.stdout


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        _docker("version", "--format", "{{.Server.Version}}", timeout=90)
    except (AssertionError, subprocess.TimeoutExpired):
        return False
    return True


class Agent:
    def __init__(self) -> None:
        self.keyring = Keyring.parse(KEYS)
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=120)

    def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        data = json.dumps(body).encode() if body is not None else b""
        headers = sign(self.keyring, method, path, data)
        if body is not None:
            headers["content-type"] = "application/json"
        return self.http.request(method, path, content=data, headers=headers)

    def get(self, path: str) -> Any:
        r = self.call("GET", path)
        assert r.status_code == 200, r.text
        return r.json()

    def job(self, path: str, body: Any = None, limit_s: float = 2400) -> dict[str, Any]:
        r = self.call("POST", path, body)
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]
        deadline = time.monotonic() + limit_s
        while time.monotonic() < deadline:
            job: dict[str, Any] = self.get(f"/v1/jobs/{job_id}")
            if job["status"] != "running":
                return job
            time.sleep(3)
        raise AssertionError(f"job {path} did not finish in {limit_s}s")

    def probe(self) -> dict[str, Any]:
        r = self.call("POST", "/v1/probe")
        assert r.status_code == 200, r.text
        result: dict[str, Any] = r.json()
        return result

    def memory_mb(self, project: str) -> float:
        out = _docker("stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}")
        total = 0.0
        for line in out.splitlines():
            name, _, usage = line.partition(" ")
            if not name.startswith(project):
                continue
            m = re.match(r"\s*([\d.]+)\s*([KMG]?i?B)", usage)
            if m:
                total += float(m.group(1)) * _UNITS.get(m.group(2), 1.0)
        return round(total, 1)


@pytest.fixture(scope="module")
def agent(request: pytest.FixtureRequest) -> Iterator[Agent]:
    # Tens of minutes of builds: only when asked for, never in a plain `pytest tests`.
    markexpr = request.config.option.markexpr or ""
    if "docker" not in markexpr or "not docker" in markexpr:
        pytest.skip("real Docker tests run only with -m docker")
    if not _docker_available():
        pytest.skip("no Docker daemon")
    _docker("build", "-f", "backend/Dockerfile.testbed-agent", "-t", IMAGE, str(REPO))
    if EDGE not in _docker("network", "ls", "--format", "{{.Name}}").split():
        _docker("network", "create", EDGE)
    _docker("rm", "-f", NAME, check=False)
    _docker("run", "-d", "--name", NAME,
            # Grouped under the aegis project in Docker, like the real agent.
            "--label", "com.docker.compose.project=aegis",
            "--label", "com.docker.compose.service=testbed-agent-docker-test",
            "--network", EDGE, "-p", f"127.0.0.1:{PORT}:8002",
            "-v", "/var/run/docker.sock:/var/run/docker.sock",
            "-e", f"AEGIS_SIGNING_KEYS={KEYS}", "-e", f"AEGIS_AGENT_CONTAINER={NAME}", IMAGE)
    a = Agent()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if a.http.get("/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    try:
        yield a
    finally:
        try:
            a.job("/v1/reset", limit_s=600)
        finally:
            _docker("rm", "-fv", NAME, check=False)
            for ref in _docker("images", "--format", "{{.Repository}}:{{.Tag}}").split():
                if ref.startswith("aegis-testbed/") or ref == IMAGE:
                    _docker("image", "rm", "-f", ref, check=False)


def _journey(agent: Agent, testbed: str, run_id: str) -> None:
    # Unsigned requests never reach a handler.
    assert agent.http.get("/v1/state").status_code == 401

    t0 = time.monotonic()
    job = agent.job(f"/v1/testbeds/{testbed}/start")
    start_s = round(time.monotonic() - t0, 1)
    assert job["status"] == "done", job
    state = agent.get("/v1/state")
    assert state["phase"] == "running"
    steps = [p["step"] for p in state["progress"]]
    assert steps[0] == "pulling images" and steps[-1] == "first probe", steps
    assert all(p["status"] == "done" for p in state["progress"])

    before = agent.probe()
    assert before["ok"], before
    time.sleep(10)
    memory = agent.memory_mb("aegis-testbed")

    # Only one testbed at a time.
    other = "boutique" if testbed == "voting" else "voting"
    assert agent.call("POST", f"/v1/testbeds/{other}/start").status_code == 409

    t0 = time.monotonic()
    broke = agent.job("/v1/break", {"run_id": run_id, "allow_llm": False}, limit_s=3600)
    break_s = round(time.monotonic() - t0, 1)
    assert broke["status"] == "done", broke
    assert set(broke["result"]) == {"broken", "attempts"}
    assert agent.get("/v1/state")["phase"] == "broken"
    after = agent.probe()
    assert not after["ok"], after
    assert agent.call("GET", f"/v1/runs/{run_id}/reveal").status_code == 409

    files = agent.get("/v1/source/tree")["files"]
    assert files and not any(".git" in f or f.endswith(".orig") for f in files)
    assert agent.get("/v1/metrics")["services"]

    assert agent.call("POST", f"/v1/runs/{run_id}/close").status_code == 200
    reveal = agent.get(f"/v1/runs/{run_id}/reveal")
    assert reveal["method"] == "mutation" and reveal["diff"]

    assert agent.job("/v1/reset", limit_s=600)["status"] == "done"
    assert agent.get("/v1/state")["phase"] == "stopped"
    t0 = time.monotonic()
    assert agent.job(f"/v1/testbeds/{testbed}/start")["status"] == "done"
    warm_s = round(time.monotonic() - t0, 1)
    assert agent.probe()["ok"]
    assert agent.job(f"/v1/testbeds/{testbed}/stop", limit_s=600)["status"] == "done"
    print(json.dumps({"testbed": testbed, "start_s": start_s, "warm_start_s": warm_s,
                      "memory_mb": memory, "break_s": break_s,
                      "break_attempts": broke["result"]["attempts"],
                      "broken": {k: reveal[k] for k in ("service", "file", "fault_type")},
                      "failed_steps": [s["name"] for s in after["steps"] if not s["ok"]]}))


def test_voting_start_break_reset(agent: Agent) -> None:
    _journey(agent, "voting", "dockertest-voting")


def test_boutique_start_break_reset(agent: Agent) -> None:
    _journey(agent, "boutique", "dockertest-boutique")
