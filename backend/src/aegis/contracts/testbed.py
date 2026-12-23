"""Wire models of the testbed agent HTTP API (docs/rebuild/DESIGN.md section 4).

Shared by the server (``aegis.testbed``) and the client (``aegis.clients.testbed``)
so the two cannot drift. No I/O, no imports from outer layers.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Phase(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    BREAKING = "breaking"
    BROKEN = "broken"
    PATCHING = "patching"
    STOPPING = "stopping"
    ERROR = "error"


class JobStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class ServiceInfo(_Model):
    name: str
    language: str
    breakable: bool


class TestbedInfo(_Model):
    id: str
    name: str
    services: list[ServiceInfo]
    approx_memory_mb: int
    approx_start_s: int


class ProgressStep(_Model):
    step: str
    status: str  # pending | running | done | failed
    detail: str = ""
    at: float


class ServiceState(_Model):
    name: str
    state: str
    health: str
    restarts: int = 0


class AgentState(_Model):
    active: str | None
    phase: Phase
    progress: list[ProgressStep] = Field(default_factory=list)
    services: list[ServiceState] = Field(default_factory=list)
    app_path: str = "/app"
    results_path: str | None = None
    error: str | None = None


class JobRef(_Model):
    job_id: str


class AgentJob(_Model):
    job_id: str
    kind: str
    status: JobStatus
    result: dict[str, Any] | None = None
    error: str | None = None


class BreakRequest(_Model):
    run_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    allow_llm: bool = True


class BreakResult(_Model):
    broken: bool
    attempts: int


class Reveal(_Model):
    service: str
    file: str
    fault_type: str
    description: str
    diff: str
    method: str  # llm | mutation
    attempts: int


class ProbeStep(_Model):
    name: str
    ok: bool
    status: int | None = None
    latency_ms: float = 0.0
    detail: str = ""


class ProbeResult(_Model):
    ok: bool
    at: float
    steps: list[ProbeStep]

    def failed_steps(self) -> list[str]:
        return [s.name for s in self.steps if not s.ok]


class Sample(_Model):
    at: float
    ok: bool
    latency_ms: float
    failed: list[str] = Field(default_factory=list)


class Samples(_Model):
    samples: list[Sample]


class Logs(_Model):
    service: str
    lines: list[str]


class ServiceMetrics(_Model):
    name: str
    state: str
    health: str
    restarts: int = 0
    cpu_pct: float | None = None
    mem_mb: float | None = None


class Metrics(_Model):
    services: list[ServiceMetrics]


class SourceTree(_Model):
    files: list[str]


class SourceFile(_Model):
    path: str
    start: int
    end: int
    total_lines: int
    text: str


class SearchRequest(_Model):
    pattern: str = Field(min_length=2, max_length=200)
    service: str | None = Field(default=None, max_length=64)


class SearchMatch(_Model):
    path: str
    line: int
    text: str


class SearchResult(_Model):
    matches: list[SearchMatch]


class Edit(_Model):
    path: str = Field(min_length=1, max_length=300)
    search: str = Field(min_length=1, max_length=20_000)
    replace: str = Field(max_length=20_000)


class PatchRequest(_Model):
    run_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    edits: list[Edit] = Field(min_length=1, max_length=10)


class RollbackRequest(_Model):
    run_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


class TestOutcome(_Model):
    name: str
    ok: bool
    detail: str = ""


class PatchTestResult(_Model):
    applied: bool
    diff: str
    build_ok: bool
    build_log_tail: str = ""
    probe_before: ProbeResult | None = None
    probe_after: ProbeResult | None = None
    tests: list[TestOutcome] = Field(default_factory=list)
    ok: bool


class PatchApplyResult(_Model):
    applied: bool
    diff: str
    build_ok: bool
    probe_after: ProbeResult | None = None
    ok: bool


class RollbackResult(_Model):
    rolled_back: bool
    probe_after: ProbeResult | None = None


class Health(_Model):
    ok: bool
    version: str
