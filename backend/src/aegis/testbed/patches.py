"""Agent-written patches: validate, test in a candidate project, apply, roll back.

Validation runs before any job starts, so a refused edit is a 4xx, not a
failed job. A patch may only change existing source files of a service of the
running testbed; never a Dockerfile, a manifest, a lockfile or a dotfile; and
each ``search`` must match exactly once.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from aegis.contracts.testbed import (
    Edit,
    PatchApplyResult,
    PatchTestResult,
    ProbeResult,
    ProbeStep,
    RollbackResult,
    TestOutcome,
)
from aegis.core.errors import ExternalServiceError, ValidationError
from aegis.testbed.catalog import CANDIDATE_PREFIX, Build, TestbedSpec, UnitTests
from aegis.testbed.docker_ops import CmdResult, Docker
from aegis.testbed.probes import ProbeTarget
from aegis.testbed.stack import (
    BUILD_TIMEOUT_S,
    DOWN_TIMEOUT_S,
    UP_TIMEOUT_S,
    Stack,
    candidate_network,
    candidate_service,
)
from aegis.testbed.workspace import MAX_FILE_BYTES, Workspace, check_relpath, unified_diff

ALLOWED_SUFFIXES = frozenset({".py", ".js", ".cs", ".go", ".java", ".html"})
_FORBIDDEN = re.compile(
    r"(?i)dockerfile|compose|package(-lock)?\.json|go\.(mod|sum)|requirements|\.csproj|"
    r"\.sln|gradle|pom\.xml|\.lock|yarn"
)
# A patch that edits the tests could make them pass by weakening them, so
# test files are never patchable.
_TEST_FILE = re.compile(
    r"(_test\.go|_test\.py|\.test\.js|\.spec\.js|Test\.java|Tests\.cs)$|^test_.*\.py$"
)
GO_TEST_TIMEOUT_S = 600.0
CANDIDATE_PROBE_S = 180.0
LIVE_PROBE_S = 150.0


class PatchRejected(ValidationError):
    code = "PATCH_REJECTED"
    http_status = 422


@dataclass(frozen=True, slots=True)
class PreparedPatch:
    files: dict[str, tuple[str, str]]  # path -> (before, after)
    services: list[str]
    diff: str


def prepare(spec: TestbedSpec, ws: Workspace, edits: list[Edit]) -> PreparedPatch:
    after: dict[str, str] = {}
    before: dict[str, str] = {}
    services: set[str] = set()
    for e in edits:
        p = check_relpath(e.path)
        if p.suffix not in ALLOWED_SUFFIXES or _FORBIDDEN.search(p.name) or p.parts[0] == "aegis":
            raise PatchRejected(f"{e.path}: only application source files may be patched")
        if _TEST_FILE.search(p.name):
            raise PatchRejected(f"{e.path}: test files may not be patched; fix the code instead")
        svc = spec.service_for_path(e.path)
        if svc is None or svc.build is Build.NONE:
            raise PatchRejected(f"{e.path}: not inside a service of this testbed")
        ws.resolve(spec.id, e.path)  # existence, symlinks, containment
        text = after.get(e.path)
        if text is None:
            text = ws.read_text(spec.id, e.path)
            before[e.path] = text
        count = text.count(e.search)
        if count != 1:
            raise PatchRejected(
                f"{e.path}: search text matches {count} times; it must match exactly once"
            )
        after[e.path] = text.replace(e.search, e.replace, 1)
        if len(after[e.path].encode()) > MAX_FILE_BYTES:
            raise PatchRejected(f"{e.path}: patched file too large")
        services.add(svc.name)
    if all(after[p] == before[p] for p in after):
        raise PatchRejected("the edits change nothing")
    diff = "".join(unified_diff(p, before[p], after[p]) for p in sorted(after))
    return PreparedPatch({p: (before[p], after[p]) for p in after}, sorted(services), diff)


def _failed_probe(detail: str) -> ProbeResult:
    return ProbeResult(ok=False, at=time.time(),
                       steps=[ProbeStep(name="candidate start", ok=False, detail=detail[:300])])


class PatchRunner:
    def __init__(
        self,
        spec: TestbedSpec,
        ws: Workspace,
        stack: Stack,
        docker: Docker,
        *,
        live_probe: Callable[[], Awaitable[ProbeResult]],
        target_probe: Callable[[ProbeTarget], Awaitable[ProbeResult]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.spec = spec
        self.ws = ws
        self.stack = stack
        self.docker = docker
        self.live_probe = live_probe
        self.target_probe = target_probe
        self.sleep = sleep

    def _settle(self, services: list[str]) -> float:
        return max((s.settle_s for n in services if (s := self.spec.service(n))), default=5.0)

    async def _until_ok(self, probe: Callable[[], Awaitable[ProbeResult]], services: list[str],
                        timeout_s: float) -> ProbeResult:
        last: ProbeResult | None = None

        async def attempts() -> ProbeResult:
            nonlocal last
            await self.sleep(self._settle(services))
            # Bounded by attempts so the injected sleep governs tests; the wall
            # clock below bounds it too, since one journey on a still-broken
            # candidate can take 30s and 45 of them outlast the job budget.
            for _ in range(max(1, int(timeout_s // 4))):
                last = await probe()
                if last.ok:
                    return last
                await self.sleep(4)
            return await probe()

        try:
            return await asyncio.wait_for(attempts(), timeout_s)
        except TimeoutError:
            return last or ProbeResult(ok=False, at=time.time(), steps=[ProbeStep(
                name="user journey", ok=False,
                detail=f"the journey did not pass within {timeout_s:.0f}s")])

    # ---------------------------------------------------------------- test

    async def _unit_tests(self, job_id: str, patched: dict[str, Path]) -> list[TestOutcome]:
        out: list[TestOutcome] = []
        for name, ctx in patched.items():
            svc = self.spec.service(name)
            assert svc is not None
            label = f"{name} unit tests"
            if svc.tests is not UnitTests.GO:
                out.append(TestOutcome(name=label, ok=True, detail=f"skipped: {svc.tests_note}"))
                continue
            tag = f"{self.spec.project}/{CANDIDATE_PREFIX}test-{self.spec.id}-{name}:{job_id}"
            # Named, so a CLI timeout that leaves it running can still be removed.
            container = f"{self.spec.project}-{CANDIDATE_PREFIX}test-{job_id}-{name}"
            try:
                built = await self.docker.cli(
                    ["build", "--target", "builder", "-t", tag, str(ctx)], timeout_s=BUILD_TIMEOUT_S
                )
                if not built.ok:
                    out.append(TestOutcome(name=label, ok=False,
                                           detail="test stage did not build: " + built.tail(1200)))
                    continue
                ran = await self.docker.cli(
                    ["run", "--rm", "--name", container, "--network", "none",
                     "--memory", "1g", "--cpus", "1", "--pids-limit", "256",
                     "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                     # Grouped under aegis-testbed in Docker, hidden from live views.
                     "--label", f"com.docker.compose.project={self.spec.project}",
                     "--label", f"com.docker.compose.service={CANDIDATE_PREFIX}test-{name}",
                     "-e", "CGO_ENABLED=0", "-e", "GOTOOLCHAIN=local", "-e", "GOPROXY=off",
                     "-e", "GOFLAGS=-mod=readonly", "-w", "/src", tag, "go", "test", "./..."],
                    timeout_s=GO_TEST_TIMEOUT_S,
                )
                out.append(TestOutcome(name=label, ok=ran.ok,
                                       detail=("go test ./... passed\n" if ran.ok else "")
                                       + ran.tail(1500)))
            finally:
                await self.docker.cli(["rm", "-f", container], timeout_s=60)
                await self.docker.cli(["image", "rm", "-f", tag], timeout_s=60)
        return out

    async def _candidate_target(self, network: str) -> ProbeTarget | None:
        containers = {c.service: c for c in await self.docker.containers(self.spec.project)}

        def ip(svc: str | None) -> str | None:
            c = containers.get(candidate_service(svc)) if svc else None
            return c.ips.get(network) if c else None

        app_ip = ip(self.spec.app_service)
        if not app_ip:
            return None
        results_ip = ip(self.spec.results_service)
        db = containers.get(candidate_service("db"))
        query = None
        if db is not None:
            db_id = db.id

            async def query_fn(sql: str) -> CmdResult:
                return await self.docker.exec(db_id, ["psql", "-U", "postgres", "-tAc", sql],
                                              timeout_s=10)

            query = query_fn
        return ProbeTarget(app_url=f"http://{app_ip}:8080/app",
                           results_url=f"http://{results_ip}:8080" if results_ip else None,
                           db_query=query)

    async def test(self, job_id: str, patch: PreparedPatch) -> PatchTestResult:
        probe_before = await self.live_probe()
        scratch = self.ws.scratch(job_id)
        patched: dict[str, Path] = {}
        for name in patch.services:
            svc = self.spec.service(name)
            assert svc is not None and svc.build_context is not None
            ctx = svc.build_context
            dst = scratch / name
            shutil.copytree(self.ws.live(self.spec.id) / ctx, dst, symlinks=False)
            for rel, (_, new) in patch.files.items():
                if rel.startswith(ctx + "/"):
                    dest = dst / PurePosixPath(rel[len(ctx) + 1 :])
                    dest.write_text(new, encoding="utf-8", newline="")
            patched[name] = dst
        # Same compose project as the live testbed, so Docker shows one group.
        # Every command names the candidate file and its cand- services only,
        # and teardown removes those services, never the project.
        project = self.spec.project
        network = candidate_network(job_id)
        cand = [candidate_service(s) for s in patch.services]
        compose_file = scratch / "compose.yaml"
        compose_file.write_text(
            yaml.safe_dump(self.stack.candidate_config(job_id, patched), sort_keys=False),
            encoding="utf-8",
        )
        files = [compose_file]
        tests: list[TestOutcome] = []
        probe_after: ProbeResult | None = None
        build_ok, log_tail, connected = False, "", False
        try:
            built = await self.docker.compose(project, files, ["build", *cand],
                                              timeout_s=BUILD_TIMEOUT_S)
            build_ok, log_tail = built.ok, built.tail()
            if build_ok:
                tests = await self._unit_tests(job_id, patched)
                up = await self.docker.compose(project, files, ["up", "-d", "--no-build"],
                                               timeout_s=UP_TIMEOUT_S)
                if not up.ok:
                    probe_after = _failed_probe("candidate did not start: " + up.tail(300))
                else:
                    await self.docker.connect_self(network)
                    connected = True
                    target = await self._candidate_target(network)
                    if target is None:
                        probe_after = _failed_probe("candidate front service has no address")
                    else:
                        probe_after = await self._until_ok(
                            lambda: self.target_probe(target), patch.services, CANDIDATE_PROBE_S
                        )
        finally:
            if connected:
                with contextlib.suppress(ExternalServiceError):
                    await self.docker.disconnect_self(network)
            await self.docker.compose(project, files, ["rm", "-s", "-f", "-v"],
                                      timeout_s=DOWN_TIMEOUT_S)
            await self.docker.cli(["network", "rm", network], timeout_s=60)
            for tag in self.stack.candidate_images(job_id, patched):
                await self.docker.cli(["image", "rm", "-f", tag], timeout_s=60)
            self.ws.drop_scratch(job_id)
        ok = bool(build_ok and probe_after is not None and probe_after.ok
                  and all(t.ok for t in tests))
        return PatchTestResult(applied=True, diff=patch.diff, build_ok=build_ok,
                               build_log_tail=log_tail, probe_before=probe_before,
                               probe_after=probe_after, tests=tests, ok=ok)

    # --------------------------------------------------------------- apply

    async def apply(self, run_id: str, patch: PreparedPatch) -> PatchApplyResult:
        self.ws.snapshot(run_id, self.spec.id, sorted(patch.files))
        for rel, (_, new) in patch.files.items():
            self.ws.write_live(self.spec.id, rel, new)
        build_ok = True
        for name in patch.services:
            if not (await self.stack.rebuild(name)).ok:
                build_ok = False
                break
        if build_ok:
            probe_after = await self._until_ok(self.live_probe, patch.services, LIVE_PROBE_S)
        else:
            probe_after = await self.live_probe()
        return PatchApplyResult(applied=True, diff=patch.diff, build_ok=build_ok,
                                probe_after=probe_after, ok=build_ok and probe_after.ok)

    async def rollback(self, run_id: str) -> RollbackResult:
        rels = self.ws.restore_snapshot(run_id, self.spec.id)
        names = sorted({s.name for r in rels if (s := self.spec.service_for_path(r))})
        for name in names:
            result = await self.stack.revert_to_release(name)
            if not result.ok:
                raise ExternalServiceError(f"rebuilding {name} after rollback failed",
                                           retryable=False)
        await self.sleep(self._settle(names))
        return RollbackResult(rolled_back=True, probe_after=await self.live_probe())
