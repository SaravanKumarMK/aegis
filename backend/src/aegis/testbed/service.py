"""The testbed agent's state machine and fixed actions.

One testbed at a time, one Docker-mutating job at a time (``_busy`` is set
synchronously on submit, so two requests cannot both pass the check).
Long actions return a job id; reads answer directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from aegis.contracts.testbed import (
    AgentState,
    BreakRequest,
    Logs,
    Metrics,
    PatchRequest,
    Phase,
    ProbeResult,
    ProbeStep,
    ProgressStep,
    Reveal,
    RollbackRequest,
    SearchMatch,
    SearchRequest,
    SearchResult,
    ServiceMetrics,
    ServiceState,
    SourceFile,
    SourceTree,
    TestbedInfo,
)
from aegis.core.errors import (
    DomainError,
    ExternalServiceError,
    LeaseConflict,
    NotFoundError,
)
from aegis.core.logging import get_logger
from aegis.llm.base import LLM
from aegis.testbed import catalog
from aegis.testbed.breaker import Breaker
from aegis.testbed.catalog import Build, TestbedSpec
from aegis.testbed.config import AgentSettings
from aegis.testbed.docker_ops import CmdResult, Docker
from aegis.testbed.jobs import JobTable
from aegis.testbed.patches import PatchRunner, prepare
from aegis.testbed.probes import Prober, ProbeTarget, run_probe
from aegis.testbed.stack import Stack, wait_for
from aegis.testbed.vault import Vault
from aegis.testbed.workspace import Workspace

log = get_logger(__name__)

HEALTHY_TIMEOUT_S = 180.0
FIRST_PROBE_TIMEOUT_S = 240.0
RECOVER_TIMEOUT_S = 180.0
# Below the control plane's probe timeout (clients/testbed.py PROBE_TIMEOUT_S).
PROBE_DEADLINE_S = 90.0
MAX_LOG_TAIL = 400
_PROBING = frozenset({Phase.RUNNING, Phase.BROKEN, Phase.BREAKING, Phase.PATCHING})

ProbeFn = Callable[[str, ProbeTarget], Awaitable[ProbeResult]]


class Busy(LeaseConflict):
    code = "AGENT_BUSY"


class WrongPhase(DomainError):
    code = "WRONG_PHASE"


class StepFailed(ExternalServiceError):
    code = "STEP_FAILED"
    retryable = False


def _check(result: CmdResult, what: str) -> None:
    if not result.ok:
        raise StepFailed(f"{what} failed: {result.tail(800)}")


class TestbedAgent:
    __test__ = False  # not a pytest class, despite the name

    def __init__(
        self,
        settings: AgentSettings,
        docker: Docker,
        *,
        llm: LLM | None = None,
        rng: random.Random | None = None,
        probe_fn: ProbeFn = run_probe,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.docker = docker
        self.llm = llm
        self.rng = rng or random.SystemRandom()
        self.probe_fn = probe_fn
        self.sleep = sleep
        self.ws = Workspace(settings.sources_root, settings.work_root)
        self.vault = Vault(settings.vault_root)
        self.jobs = JobTable(200)
        self.active: TestbedSpec | None = None
        self.phase = Phase.STOPPED
        self.progress: list[ProgressStep] = []
        self.error: str | None = None
        self._busy: str | None = None
        self.prober = Prober(self._probe_quiet, self._should_probe,
                             interval=settings.probe_interval_s)

    # ------------------------------------------------------------ lifecycle

    async def startup(self) -> None:
        self.ws.init({t.id: t.source_dirname for t in catalog.TESTBEDS.values()})
        self.vault.init()
        try:
            await self.docker.ensure_network(self.settings.edge_network)
            # All testbeds share one project; the running app service says which.
            found = await self.docker.containers(catalog.PROJECT)
            for c in found:
                if catalog.is_candidate(c.service):
                    # A patch test cut short by a restart: its copy is not wanted.
                    await self.docker.cli(["rm", "-f", "-v", c.id], timeout_s=60)
            running = {c.service for c in found
                       if c.state == "running" and not catalog.is_candidate(c.service)}
            for spec in catalog.TESTBEDS.values():
                if spec.app_service in running:
                    self.active = spec
                    self.phase = Phase.BROKEN if self.vault.has_open() else Phase.RUNNING
                    break
        except ExternalServiceError as exc:
            self.error = f"docker unavailable at startup: {exc.message}"
            log.error("docker unavailable at startup", error=exc.message)
        self.prober.start()

    async def shutdown(self) -> None:
        await self.prober.stop()
        await self.jobs.cancel_all()

    # -------------------------------------------------------------- helpers

    def stack(self, spec: TestbedSpec | None = None) -> Stack:
        spec = spec or self._require_active()
        return Stack(spec, self.ws, self.docker)

    def _require_active(self) -> TestbedSpec:
        if self.active is None:
            raise WrongPhase("no testbed is running")
        return self.active

    def _require_phase(self, *phases: Phase) -> TestbedSpec:
        spec = self._require_active()
        if self.phase not in phases:
            raise WrongPhase(f"not allowed while the testbed is {self.phase.value}")
        return spec

    def _submit(self, kind: str, fn: Callable[[], Awaitable[dict[str, Any] | None]],
                *, redact: bool = False) -> str:
        if self._busy is not None:
            raise Busy(f"another operation is running ({self._busy})")
        self._busy = kind

        async def run() -> dict[str, Any] | None:
            try:
                return await fn()
            finally:
                self._busy = None

        try:
            return self.jobs.submit(kind, run, redact=redact)
        except Exception:
            self._busy = None
            raise

    def _check_idle(self) -> None:
        if self._busy is not None:
            raise Busy(f"another operation is running ({self._busy})")

    @contextlib.asynccontextmanager
    async def _step(self, name: str) -> AsyncIterator[ProgressStep]:
        step = ProgressStep(step=name, status="running", at=time.time())
        self.progress.append(step)
        try:
            yield step
        except BaseException as exc:
            step.status = "failed"
            step.detail = step.detail or getattr(exc, "message", type(exc).__name__)[:500]
            raise
        step.status = "done"

    def _target(self, spec: TestbedSpec) -> ProbeTarget:
        query = None
        if spec.service("db") is not None:

            async def query_fn(sql: str) -> CmdResult:
                db = await Stack(spec, self.ws, self.docker).container("db")
                if db is None:
                    return CmdResult(1, "database container not found")
                return await self.docker.exec(db.id, ["psql", "-U", "postgres", "-tAc", sql],
                                              timeout_s=10)

            query = query_fn
        return ProbeTarget(
            app_url=self.settings.app_url,
            results_url=self.settings.results_url if spec.results_service else None,
            db_query=query,
        )

    async def _probe_quiet(self) -> ProbeResult | None:
        spec = self.active
        if spec is None:
            return None
        return await self.probe_fn(spec.id, self._target(spec))

    def _should_probe(self) -> bool:
        return self.active is not None and self.phase in _PROBING

    async def probe_live(self) -> ProbeResult:
        spec = self._require_active()
        try:
            # A broken app can make every step wait out its own deadline; the
            # whole journey still answers in bounded time, as a failed check.
            result = await asyncio.wait_for(self.probe_fn(spec.id, self._target(spec)),
                                            timeout=PROBE_DEADLINE_S)
        except TimeoutError:
            result = ProbeResult(ok=False, at=time.time(), steps=[ProbeStep(
                name="user journey", ok=False,
                detail=f"the journey did not finish in {PROBE_DEADLINE_S:.0f}s")])
        self.prober.record(result)
        return result

    async def _probe_until_ok(self, timeout_s: float, interval: float = 3.0) -> ProbeResult:
        last: ProbeResult | None = None

        async def attempts() -> ProbeResult:
            nonlocal last
            # Attempts bound it under an injected sleep; the wall clock bounds
            # it for real, since one journey on a broken app can take 90s.
            for _ in range(max(1, int(timeout_s // interval))):
                last = await self.probe_live()
                if last.ok:
                    return last
                await self.sleep(interval)
            return await self.probe_live()

        try:
            return await asyncio.wait_for(attempts(), timeout_s)
        except TimeoutError:
            return last or ProbeResult(ok=False, at=time.time(), steps=[ProbeStep(
                name="user journey", ok=False,
                detail=f"the journey did not pass within {timeout_s:.0f}s")])

    async def _all_healthy(self) -> bool:
        spec = self._require_active()
        by_name = {c.service: c for c in await self.stack(spec).containers()}
        for svc in spec.services:
            c = by_name.get(svc.name)
            if c is None or c.state != "running" or c.health not in ("healthy", "none"):
                return False
        return True

    # ----------------------------------------------------------------- reads

    def testbeds(self) -> list[TestbedInfo]:
        return [t.info() for t in catalog.TESTBEDS.values()]

    async def state(self) -> AgentState:
        services: list[ServiceState] = []
        if self.active is not None:
            with contextlib.suppress(ExternalServiceError):
                services = [
                    ServiceState(name=c.service, state=c.state, health=c.health,
                                 restarts=c.restarts)
                    for c in sorted(await self.stack().containers(), key=lambda c: c.service)
                ]
        spec = self.active
        return AgentState(
            active=spec.id if spec else None,
            phase=self.phase,
            progress=list(self.progress),
            services=services,
            app_path="/app",
            results_path="/results" if spec and spec.results_service else None,
            error=self.error,
        )

    async def logs(self, service: str, tail: int) -> Logs:
        spec = self._require_active()
        if spec.service(service) is None:
            raise NotFoundError("no such service")
        tail = max(1, min(tail, MAX_LOG_TAIL))
        container = await self.stack(spec).container(service)
        if container is None:
            return Logs(service=service, lines=[])
        text = await self.docker.logs(container.id, tail)
        return Logs(service=service, lines=text.splitlines()[-tail:])

    async def metrics(self) -> Metrics:
        containers = await self.stack().containers()
        stats = await asyncio.gather(*(self.docker.stats(c.id) for c in containers),
                                     return_exceptions=True)
        out = []
        for c, s in zip(containers, stats, strict=True):
            cpu, mem = s if isinstance(s, tuple) else (None, None)
            out.append(ServiceMetrics(name=c.service, state=c.state, health=c.health,
                                      restarts=c.restarts, cpu_pct=cpu, mem_mb=mem))
        return Metrics(services=sorted(out, key=lambda m: m.name))

    def _service_dir(self, spec: TestbedSpec, service: str | None) -> str | None:
        if service is None:
            return None
        svc = spec.service(service)
        if svc is None:
            raise NotFoundError("no such service")
        if svc.source_dir is None:
            raise NotFoundError("this service has no source in the testbed")
        return svc.source_dir

    def tree(self, service: str | None) -> SourceTree:
        spec = self._require_active()
        return SourceTree(files=self.ws.tree(spec.id, self._service_dir(spec, service)))

    def file(self, path: str, start: int, end: int | None) -> SourceFile:
        spec = self._require_active()
        s, e, total, text = self.ws.read_window(spec.id, path, start, end)
        return SourceFile(path=path, start=s, end=e, total_lines=total, text=text)

    def search(self, req: SearchRequest) -> SearchResult:
        spec = self._require_active()
        found = self.ws.search(spec.id, req.pattern, self._service_dir(spec, req.service))
        return SearchResult(matches=[SearchMatch(path=p, line=n, text=t) for p, n, t in found])

    async def probe(self) -> ProbeResult:
        self._require_phase(*_PROBING)
        return await self.probe_live()

    # -------------------------------------------------------------- actions

    def start(self, testbed_id: str) -> str:
        spec = catalog.get(testbed_id)
        if spec is None:
            raise NotFoundError("no such testbed")
        self._check_idle()
        if self.active is not None and self.phase is not Phase.STOPPED:
            raise WrongPhase("a testbed is already running; only one runs at a time")
        job = self._submit("start", lambda: self._do_start(spec))
        self.active, self.phase, self.error, self.progress = spec, Phase.STARTING, None, []
        return job

    async def _do_start(self, spec: TestbedSpec) -> dict[str, Any]:
        stack = self.stack(spec)
        t0 = time.monotonic()
        try:
            await self.docker.ensure_network(self.settings.edge_network)
            async with self._step("pulling images"):
                _check(await stack.pull(), "pulling images")
            for svc in stack.built_services():
                async with self._step(f"building {svc}"):
                    _check(await stack.build(svc), f"building {svc}")
            for svc in spec.start_order:
                async with self._step(f"starting {svc}"):
                    _check(await stack.up([svc]), f"starting {svc}")
            async with self._step("waiting for healthy") as step:
                if not await wait_for(self._all_healthy, timeout_s=HEALTHY_TIMEOUT_S):
                    step.detail = "some services did not become healthy"
                    raise StepFailed(step.detail)
            async with self._step("first probe") as step:
                result = await self._probe_until_ok(FIRST_PROBE_TIMEOUT_S)
                if not result.ok:
                    step.detail = "the user journey did not pass: " + ", ".join(
                        result.failed_steps())
                    raise StepFailed(step.detail)
                step.detail = f"journey passed in {sum(s.latency_ms for s in result.steps):.0f} ms"
        except Exception as exc:
            self.phase = Phase.ERROR
            self.error = getattr(exc, "message", type(exc).__name__)[:1000]
            raise
        self.phase = Phase.RUNNING
        return {"testbed": spec.id, "seconds": round(time.monotonic() - t0, 1)}

    def stop(self, testbed_id: str) -> str:
        spec = self._require_active()
        if spec.id != testbed_id:
            raise WrongPhase("that testbed is not running")
        self._check_idle()

        async def run() -> dict[str, Any]:
            self.phase = Phase.STOPPING
            try:
                _check(await self.stack(spec).down(), "stopping")
            except Exception as exc:
                self.phase, self.error = Phase.ERROR, getattr(exc, "message", "stop failed")
                raise
            self.active, self.phase, self.progress = None, Phase.STOPPED, []
            return {"stopped": spec.id}

        return self._submit("stop", run)

    def reset(self) -> str:
        self._check_idle()

        async def run() -> dict[str, Any]:
            self.phase = Phase.STOPPING
            try:
                for spec in catalog.TESTBEDS.values():
                    stack = Stack(spec, self.ws, self.docker)
                    _check(await stack.down(), f"stopping {spec.id}")
                    self.ws.restore_live(spec.id)
                    stack.drop_overrides()
                self.vault.clear()
                self.ws.clear_snapshots()
                self.prober.samples.clear()
            except Exception as exc:
                self.phase, self.error = Phase.ERROR, getattr(exc, "message", "reset failed")
                raise
            self.active, self.phase, self.progress, self.error = None, Phase.STOPPED, [], None
            return {"reset": True}

        return self._submit("reset", run)

    # ---------------------------------------------------------------- break

    def break_(self, req: BreakRequest) -> str:
        spec = self._require_phase(Phase.RUNNING)
        self._check_idle()
        if self.vault.exists(req.run_id):
            raise WrongPhase("this run already has a break")
        breaker = Breaker(spec, self.ws, self.vault, _Host(self, spec), self.llm,
                          rng=self.rng, sleep=self.sleep)

        async def run() -> dict[str, Any]:
            try:
                result = await breaker.run(req.run_id, allow_llm=req.allow_llm)
            except Exception:
                # Failing after the vault write (say, recreating the apps) leaves
                # the fault in place, so the testbed is broken, not running.
                self.phase = Phase.BROKEN if self.vault.has_open() else Phase.RUNNING
                raise
            self.phase = Phase.BROKEN
            return result.model_dump()

        job = self._submit("break", run, redact=True)
        self.phase = Phase.BREAKING
        return job

    def close(self, run_id: str) -> dict[str, bool]:
        self.vault.close(run_id)
        return {"closed": True}

    def reveal(self, run_id: str) -> Reveal:
        return self.vault.reveal(run_id)

    # -------------------------------------------------------------- patches

    def _runner(self, spec: TestbedSpec) -> PatchRunner:
        return PatchRunner(
            spec, self.ws, self.stack(spec), self.docker,
            live_probe=self.probe_live,
            target_probe=lambda target: self.probe_fn(spec.id, target),
            sleep=self.sleep,
        )

    def patch_test(self, req: PatchRequest) -> str:
        spec = self._require_phase(Phase.RUNNING, Phase.BROKEN)
        self._check_idle()
        patch = prepare(spec, self.ws, req.edits)
        runner = self._runner(spec)
        holder: dict[str, str] = {}

        async def run() -> dict[str, Any]:
            return (await runner.test(holder["id"], patch)).model_dump()

        holder["id"] = self._submit("patch_test", run)
        return holder["id"]

    def patch_apply(self, req: PatchRequest) -> str:
        spec = self._require_phase(Phase.RUNNING, Phase.BROKEN)
        self._check_idle()
        patch = prepare(spec, self.ws, req.edits)
        runner = self._runner(spec)
        before = self.phase

        async def run() -> dict[str, Any]:
            try:
                result = await runner.apply(req.run_id, patch)
            except Exception:
                self.phase = before
                raise
            self.phase = Phase.RUNNING if result.ok else Phase.BROKEN
            return result.model_dump()

        job = self._submit("patch_apply", run)
        self.phase = Phase.PATCHING
        return job

    def rollback(self, req: RollbackRequest) -> str:
        spec = self._require_phase(Phase.RUNNING, Phase.BROKEN)
        self._check_idle()
        if not (self.ws.snapshot_root / req.run_id).is_dir():
            raise NotFoundError("no applied patch to roll back for this run")
        runner = self._runner(spec)
        before = self.phase

        async def run() -> dict[str, Any]:
            try:
                result = await runner.rollback(req.run_id)
            except Exception:
                self.phase = before
                raise
            ok = result.probe_after is not None and result.probe_after.ok
            self.phase = Phase.RUNNING if ok else Phase.BROKEN
            return result.model_dump()

        job = self._submit("rollback", run)
        self.phase = Phase.PATCHING
        return job


class _Host:
    """The breaker's view of the agent. Discards build output on purpose: it
    would name the service being broken."""

    def __init__(self, agent: TestbedAgent, spec: TestbedSpec) -> None:
        self.agent = agent
        self.spec = spec
        self.stack = agent.stack(spec)

    async def rebuild(self, svc: str) -> bool:
        return (await self.stack.rebuild(svc)).ok

    async def restore(self, svc: str) -> None:
        await self.stack.revert_to_release(svc)

    async def probe(self) -> ProbeResult:
        return await self.agent.probe_live()

    async def wait_recovered(self) -> bool:
        return (await self.agent._probe_until_ok(RECOVER_TIMEOUT_S)).ok

    async def recreate_apps(self) -> None:
        apps = [s.name for s in self.spec.services if s.build is not Build.NONE]
        result = await self.stack.up(apps, recreate=True)
        if not result.ok:
            raise ExternalServiceError("recreating services failed", retryable=False)
        # Let the slowest service (a JVM) come up, or the first probes after the
        # break would report its warm-up instead of the fault.
        await self.agent.sleep(max(s.settle_s for s in self.spec.services))


__all__ = ["Busy", "TestbedAgent", "WrongPhase"]
