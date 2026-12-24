"""Security hardening of the testbed agent: probe redirects and body caps,
bounded subprocess output, the Go test container, snapshots, test-file edits
and the phase after a failed break."""

from __future__ import annotations

import asyncio
import gzip
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from tb_fakes import FakeDocker, started, wait_job

from aegis.contracts.testbed import (
    BreakRequest,
    Edit,
    JobStatus,
    PatchRequest,
    Phase,
    ProbeResult,
    ProbeStep,
    RollbackRequest,
)
from aegis.testbed import catalog
from aegis.testbed import service as service_module
from aegis.testbed.docker_ops import _OUTPUT_CAP, CmdResult, run_process
from aegis.testbed.patches import PatchRejected, PatchRunner, prepare
from aegis.testbed.probes import MAX_BODY_BYTES, StepFailed, _Browser
from aegis.testbed.service import TestbedAgent

APP = "http://tb-app:8080/app"


def _browser(handler: Any) -> _Browser:
    return _Browser(httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                      follow_redirects=False))


# ------------------------------------------------------------------ probes


async def test_probe_refuses_a_redirect_off_the_testbed() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(307, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(StepFailed, match="redirect leaves"):
        await _browser(handler).request("POST", f"{APP}/", {"vote": "a"})
    assert seen == [f"{APP}/"]  # the POST body never went anywhere else


async def test_probe_follows_a_same_origin_redirect() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/app/":
            return httpx.Response(302, headers={"location": "/app/home"})
        return httpx.Response(200, text="home")

    resp = await _browser(handler).request("GET", f"{APP}/")
    assert resp.status_code == 200 and resp.text == "home"


async def test_probe_fails_an_oversized_body() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (MAX_BODY_BYTES + 1))

    with pytest.raises(StepFailed, match="larger than"):
        await _browser(handler).request("GET", f"{APP}/")


async def test_probe_body_cap_counts_decoded_bytes_and_keeps_cookies() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=gzip.compress(b"hello page"),
                              headers={"content-encoding": "gzip", "set-cookie": "s=1; Path=/"})

    browser = _browser(handler)
    resp = await browser.request("GET", f"{APP}/")
    assert resp.text == "hello page" and browser.cookies == {"s": "1"}


class _RawTransport(httpx.AsyncBaseTransport):
    """Hands back an unread stream, as a network transport does."""

    def __init__(self, body: bytes, headers: dict[str, str]) -> None:
        self.body, self.headers = body, headers
        self.seen: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return httpx.Response(200, headers=self.headers, stream=httpx.ByteStream(self.body))


async def test_probe_refuses_a_decompression_bomb() -> None:
    # 50 MB of zeros gzips to about 50 KB: the cap must apply while inflating,
    # not after.
    transport = _RawTransport(gzip.compress(b"\0" * 50_000_000), {"content-encoding": "gzip"})
    browser = _Browser(httpx.AsyncClient(transport=transport, follow_redirects=False))
    with pytest.raises(StepFailed, match="larger than"):
        await browser.request("GET", f"{APP}/")
    assert transport.seen[0].headers["accept-encoding"] == "identity"


async def test_probe_fails_a_corrupt_gzip_body_cleanly() -> None:
    transport = _RawTransport(b"\x1f\x8b\x08\x00not really gzip", {"content-encoding": "gzip"})
    browser = _Browser(httpx.AsyncClient(transport=transport, follow_redirects=False))
    with pytest.raises(StepFailed, match="corrupt"):
        await browser.request("GET", f"{APP}/")


async def test_probe_inflates_a_small_gzip_stream() -> None:
    transport = _RawTransport(gzip.compress(b"hello page"), {"content-encoding": "gzip"})
    browser = _Browser(httpx.AsyncClient(transport=transport, follow_redirects=False))
    resp = await browser.request("GET", f"{APP}/")
    assert resp.text == "hello page"


# -------------------------------------------------------------- subprocess


async def test_run_process_keeps_a_bounded_tail() -> None:
    # 4 MB of output: only the last _OUTPUT_CAP characters come back.
    code = "import sys; sys.stdout.write('x' * 4_000_000 + 'END'); sys.stdout.flush()"
    result = await run_process([sys.executable, "-c", code], timeout_s=60)
    assert result.ok
    assert len(result.output) == _OUTPUT_CAP and result.output.endswith("xEND")


# ------------------------------------------------------------ go test run


class _HangingRun(FakeDocker):
    """``docker run`` times out, as a hung ``go test`` would."""

    async def cli(self, args: Sequence[str], *, timeout_s: float) -> CmdResult:
        self.calls.append(("cli", *args))
        return CmdResult(124, "timed out") if args[0] == "run" else CmdResult(0, "ok")


async def test_go_test_container_is_confined_and_always_removed(
    agent: TestbedAgent, tmp_path: Path
) -> None:
    docker = _HangingRun()
    spec = catalog.TESTBEDS["boutique"]

    async def never(*_: Any) -> Any:
        raise AssertionError("no probe in a unit test run")

    runner = PatchRunner(spec, agent.ws, agent.stack(spec), docker,
                         live_probe=never, target_probe=never)
    out = await runner._unit_tests("job1", {"frontend": tmp_path})
    assert out[0].ok is False
    run = next(c for c in docker.calls if c[:2] == ("cli", "run"))
    name = "aegis-testbed-cand-test-job1-frontend"
    for flag in (["--name", name], ["--pids-limit", "256"], ["--cap-drop", "ALL"],
                 ["--security-opt", "no-new-privileges"], ["--network", "none"]):
        i = run.index(flag[0])
        assert list(run[i:i + 2]) == flag
    assert "com.docker.compose.project=aegis-testbed" in run
    rm = docker.calls.index(("cli", "rm", "-f", name))
    assert rm > docker.calls.index(run)


# ---------------------------------------------------------------- patches


@pytest.mark.parametrize("path", [
    "vote/test_app.py", "vote/app_test.py", "result/server.test.js",
    "result/views/app.spec.js", "worker/WorkerTests.cs", "worker/VoteTest.java",
    "src/frontend/handlers_test.go",
])
async def test_prepare_refuses_test_files(agent: TestbedAgent, path: str) -> None:
    await started(agent)
    with pytest.raises(PatchRejected, match="test files"):
        prepare(agent.active, agent.ws,  # type: ignore[arg-type]
                [Edit(path=path, search="a", replace="b")])


async def test_second_apply_keeps_the_first_snapshot(agent: TestbedAgent) -> None:
    await started(agent)
    first = Edit(path="vote/app.py", search="option_a = os.getenv('OPTION_A', \"Cats\")",
                 replace="option_a = os.getenv('OPTION_A', \"Lions\")")
    second = Edit(path="vote/app.py", search="\"Lions\")", replace="\"Tigers\")")
    pristine = agent.ws.read_text("voting", "vote/app.py")
    for edit in (first, second):
        job = await wait_job(agent, agent.patch_apply(PatchRequest(run_id="r1", edits=[edit])))
        assert job.status is JobStatus.DONE, job.error
    assert "Tigers" in agent.ws.read_text("voting", "vote/app.py")
    job = await wait_job(agent, agent.rollback(RollbackRequest(run_id="r1")))
    assert job.status is JobStatus.DONE, job.error
    assert agent.ws.read_text("voting", "vote/app.py") == pristine


# ------------------------------------------------------------------ break


async def test_break_failing_after_the_vault_write_leaves_phase_broken(
    agent: TestbedAgent, docker: FakeDocker
) -> None:
    await started(agent)
    original = docker.compose

    async def fail_recreate(project: str, files: Any, args: Any, *, timeout_s: float) -> Any:
        if "--force-recreate" in args and len(args) > 6:  # every app at once, not one
            return CmdResult(1, "error")
        return await original(project, files, args, timeout_s=timeout_s)

    docker.compose = fail_recreate  # type: ignore[method-assign]
    job = await wait_job(agent, agent.break_(BreakRequest(run_id="run1", allow_llm=False)))
    assert job.status is JobStatus.FAILED
    assert agent.vault.has_open() and agent.phase is Phase.BROKEN


async def test_a_hung_journey_comes_back_as_a_failed_check(
    agent: TestbedAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A broken app can stall every step; the probe must answer within its own
    # deadline (below the control plane's timeout) instead of timing the run out.
    await started(agent)
    monkeypatch.setattr(service_module, "PROBE_DEADLINE_S", 0.05)

    async def stalls(testbed_id: str, target: Any) -> Any:
        await asyncio.sleep(5)

    agent.probe_fn = stalls
    result = await agent.probe()
    assert result.ok is False
    assert "did not finish" in result.steps[0].detail


async def test_a_still_broken_candidate_is_probed_within_wall_time(
    agent: TestbedAgent,
) -> None:
    # Retries are counted, but each journey on a broken candidate can take 30s,
    # so the loop must also stop on the wall clock or patch_test outlasts its job.
    spec = catalog.TESTBEDS["voting"]
    calls = 0

    async def instant(_: float) -> None:
        return None

    async def probe() -> ProbeResult:
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.sleep(5)
        step = ProbeStep(name="vote", ok=False, detail="500")
        return ProbeResult(ok=False, at=0.0, steps=[step])

    async def never(*_: Any) -> Any:
        raise AssertionError("not used")

    runner = PatchRunner(spec, agent.ws, agent.stack(spec), _HangingRun(),
                         live_probe=never, target_probe=never, sleep=instant)
    started_at = time.monotonic()
    result = await runner._until_ok(probe, ["vote"], 0.3)
    assert time.monotonic() - started_at < 2
    assert result.ok is False
    assert result.steps[0].name == "vote"
