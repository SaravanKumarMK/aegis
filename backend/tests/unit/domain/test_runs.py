from __future__ import annotations

import pytest

from aegis.core.errors import DomainError
from aegis.domain import (
    TERMINAL,
    TRANSITIONS,
    RunStatus,
    Strip,
    check_transition,
    stage_for,
    strip_for_phase,
    strip_for_run,
)

HAPPY = ["breaking", "broken", "detecting", "investigating", "diagnosing", "fixing", "testing",
         "awaiting_approval", "applying", "verifying", "fixed"]


def test_the_happy_path_is_legal() -> None:
    for a, b in zip(HAPPY, HAPPY[1:], strict=False):
        check_transition(a, b)


@pytest.mark.parametrize(("src", "dst"), [
    ("breaking", "fixed"),               # skipping every stage
    ("investigating", "awaiting_approval"),
    ("testing", "applying"),             # applying without approval
    ("awaiting_approval", "fixed"),
    ("awaiting_approval", "verifying"),
    ("fixed", "detecting"),
    ("rejected", "applying"),
    ("cancelled", "investigating"),
    ("failed", "failed"),
    ("applying", "detecting"),
    ("diagnosing", "investigating"),
])
def test_illegal_transitions_raise(src: str, dst: str) -> None:
    with pytest.raises(DomainError) as info:
        check_transition(src, dst)
    assert info.value.code == "ILLEGAL_TRANSITION"


def test_terminal_states_have_no_exits() -> None:
    for status in TERMINAL:
        assert TRANSITIONS[status] == frozenset()
        for dst in RunStatus:
            with pytest.raises(DomainError):
                check_transition(status, dst)


def test_only_awaiting_approval_reaches_applying_or_rejected() -> None:
    for src, dsts in TRANSITIONS.items():
        if src is not RunStatus.AWAITING_APPROVAL:
            assert RunStatus.REJECTED not in dsts
            assert RunStatus.APPLYING not in dsts


@pytest.mark.parametrize(("src", "dst"), [
    ("testing", "fixing"),            # retry within an attempt
    ("applying", "investigating"),    # next attempt after rollback
    ("verifying", "investigating"),
    ("diagnosing", "failed"),         # "I don't know" ends honestly
    ("awaiting_approval", "cancelled"),
])
def test_the_loops_and_endings_the_orchestrator_uses(src: str, dst: str) -> None:
    check_transition(src, dst)


def test_nothing_re_enters_breaking() -> None:
    for src in RunStatus:
        if src is not RunStatus.BREAKING:
            assert RunStatus.BREAKING not in TRANSITIONS[src]


def test_unknown_status_raises() -> None:
    with pytest.raises(DomainError):
        check_transition("breaking", "teleporting")


def test_same_status_reentry_is_allowed_for_live_runs() -> None:
    check_transition("diagnosing", "diagnosing")


def test_every_status_maps_to_a_strip() -> None:
    assert {strip_for_run(s) for s in RunStatus} <= set(Strip)
    assert strip_for_run("awaiting_approval") is Strip.AWAITING_APPROVAL
    assert strip_for_run("applying") is Strip.FIXING
    assert strip_for_run("rejected") is Strip.BROKEN
    assert strip_for_phase("running") is Strip.HEALTHY
    assert strip_for_phase(None) is Strip.IDLE


def test_stage_names() -> None:
    assert stage_for("detecting") == "detect"
    assert stage_for("broken") is None and stage_for("fixed") is None
