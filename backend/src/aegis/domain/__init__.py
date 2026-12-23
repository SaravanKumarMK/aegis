"""Run lifecycle vocabulary. No I/O, no imports from outer layers."""

from aegis.domain.runs import (
    ACTIVE_WORK,
    STAGES,
    TERMINAL,
    TRANSITIONS,
    Agent,
    EventKind,
    JobKind,
    JobStatus,
    RunStatus,
    Strip,
    check_transition,
    stage_for,
    strip_for_phase,
    strip_for_run,
)

__all__ = [
    "ACTIVE_WORK",
    "STAGES",
    "TERMINAL",
    "TRANSITIONS",
    "Agent",
    "EventKind",
    "JobKind",
    "JobStatus",
    "RunStatus",
    "Strip",
    "check_transition",
    "stage_for",
    "strip_for_phase",
    "strip_for_run",
]
