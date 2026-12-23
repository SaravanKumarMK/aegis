"""Run status, the guarded transition table, stages and the status strip."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from aegis.core.errors import DomainError


class RunStatus(StrEnum):
    BREAKING = "breaking"
    BROKEN = "broken"
    DETECTING = "detecting"
    INVESTIGATING = "investigating"
    DIAGNOSING = "diagnosing"
    FIXING = "fixing"
    TESTING = "testing"
    AWAITING_APPROVAL = "awaiting_approval"
    APPLYING = "applying"
    VERIFYING = "verifying"
    FIXED = "fixed"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


S = RunStatus
TERMINAL: Final = frozenset({S.FIXED, S.FAILED, S.REJECTED, S.CANCELLED})
_END: Final = frozenset({S.FAILED, S.CANCELLED})

# Forward edges only, plus the two loops the design needs: a failed test sends
# the run back to fixing within an attempt, and a failed apply or verify (after
# rollback) starts the next attempt at investigating. ``failed`` and
# ``cancelled`` (a reset) are reachable from any live status. Terminal states
# have no exits. The API creates runs in ``breaking``; nothing re-enters it.
TRANSITIONS: Final[dict[RunStatus, frozenset[RunStatus]]] = {
    S.BREAKING: frozenset({S.BROKEN}) | _END,
    S.BROKEN: frozenset({S.DETECTING}) | _END,
    S.DETECTING: frozenset({S.INVESTIGATING}) | _END,
    S.INVESTIGATING: frozenset({S.DIAGNOSING}) | _END,
    S.DIAGNOSING: frozenset({S.FIXING}) | _END,
    S.FIXING: frozenset({S.TESTING}) | _END,
    S.TESTING: frozenset({S.AWAITING_APPROVAL, S.FIXING}) | _END,
    S.AWAITING_APPROVAL: frozenset({S.APPLYING, S.REJECTED}) | _END,
    S.APPLYING: frozenset({S.VERIFYING, S.INVESTIGATING}) | _END,
    S.VERIFYING: frozenset({S.FIXED, S.INVESTIGATING}) | _END,
    S.FIXED: frozenset(),
    S.FAILED: frozenset(),
    S.REJECTED: frozenset(),
    S.CANCELLED: frozenset(),
}

# Statuses in which agents are working on their own, so a watching visitor's
# polls keep the session alive. Awaiting approval is excluded on purpose: an
# abandoned tab must not hold the testbed forever.
ACTIVE_WORK: Final = frozenset(
    {S.BREAKING, S.BROKEN, S.DETECTING, S.INVESTIGATING, S.DIAGNOSING, S.FIXING, S.TESTING,
     S.APPLYING, S.VERIFYING}
)


def check_transition(src: str, dst: str) -> None:
    """Raise ``DomainError`` unless ``src -> dst`` is legal.

    Re-entering the same non-terminal status is allowed so callers can attach
    fields (a diagnosis, a test result) without moving the run.
    """
    try:
        a, b = RunStatus(src), RunStatus(dst)
    except ValueError as exc:
        raise DomainError(f"unknown run status in {src!r} -> {dst!r}",
                          code="ILLEGAL_TRANSITION") from exc
    if a == b and a not in TERMINAL:
        return
    if b not in TRANSITIONS[a]:
        raise DomainError(
            f"a run cannot move from {a} to {b}",
            code="ILLEGAL_TRANSITION",
            context={"from": a.value, "to": b.value},
        )


class Strip(StrEnum):
    HEALTHY = "healthy"
    BROKEN = "broken"
    INVESTIGATING = "investigating"
    AWAITING_APPROVAL = "awaiting_approval"
    FIXING = "fixing"
    FIXED = "fixed"
    FAILED = "failed"
    IDLE = "idle"


_STRIP: Final[dict[RunStatus, Strip]] = {
    S.BREAKING: Strip.BROKEN,
    S.BROKEN: Strip.BROKEN,
    S.DETECTING: Strip.INVESTIGATING,
    S.INVESTIGATING: Strip.INVESTIGATING,
    S.DIAGNOSING: Strip.INVESTIGATING,
    # Writing and testing a candidate patch happens before approval and changes
    # nothing live, so to a visitor it is still "investigating".
    S.FIXING: Strip.INVESTIGATING,
    S.TESTING: Strip.INVESTIGATING,
    S.AWAITING_APPROVAL: Strip.AWAITING_APPROVAL,
    S.APPLYING: Strip.FIXING,
    S.VERIFYING: Strip.FIXING,
    S.FIXED: Strip.FIXED,
    S.FAILED: Strip.FAILED,
    # The human said no: the app is still broken.
    S.REJECTED: Strip.BROKEN,
    S.CANCELLED: Strip.IDLE,
}


def strip_for_run(status: str) -> Strip:
    return _STRIP[RunStatus(status)]


def strip_for_phase(phase: str | None) -> Strip:
    """Strip when no run is current, from the testbed agent's phase."""
    return {
        "running": Strip.HEALTHY,
        "broken": Strip.BROKEN,
        "breaking": Strip.BROKEN,
        "patching": Strip.FIXING,
        "error": Strip.FAILED,
    }.get(phase or "", Strip.IDLE)


# (stage name, label, status that starts it)
STAGES: Final[tuple[tuple[str, str, RunStatus], ...]] = (
    ("break", "Break", S.BREAKING),
    ("detect", "Detect", S.DETECTING),
    ("investigate", "Investigate", S.INVESTIGATING),
    ("diagnose", "Diagnose", S.DIAGNOSING),
    ("fix", "Fix", S.FIXING),
    ("test", "Test", S.TESTING),
    ("approve", "Approve", S.AWAITING_APPROVAL),
    ("apply", "Apply", S.APPLYING),
    ("verify", "Verify", S.VERIFYING),
)
_STAGE_BY_STATUS: Final = {status: name for name, _, status in STAGES}


def stage_for(status: str) -> str | None:
    """The stage a status belongs to, or None (``broken`` and terminal states)."""
    return _STAGE_BY_STATUS.get(RunStatus(status))


class Agent(StrEnum):
    DETECT = "detect"
    INVESTIGATE = "investigate"
    DIAGNOSE = "diagnose"
    FIX = "fix"
    TEST = "test"
    APPROVE = "approve"
    APPLY = "apply"
    VERIFY = "verify"
    SYSTEM = "system"
    BREAKER = "breaker"


class EventKind(StrEnum):
    STEP = "step"
    THOUGHT = "thought"
    TOOL = "tool"
    MODEL_WAIT = "model_wait"
    RESULT = "result"
    ERROR = "error"
    STAGE = "stage"


class JobKind(StrEnum):
    INVESTIGATE = "investigate"
    APPLY = "apply"
    RESET = "reset"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
