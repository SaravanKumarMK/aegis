"""End-to-end behaviour of the two agent jobs against fakes."""

from __future__ import annotations

from typing import Any

import pytest
from agent_fakes import (
    FILE,
    FakeStore,
    FakeTestbed,
    apply_result,
    diagnosis,
    fix_script,
    happy_script,
    investigate_script,
    probe,
    ptest,
)

from aegis.agents import prompts
from aegis.agents.orchestrator import (
    MSG_BREAK_FAILED,
    MSG_BUDGET,
    MSG_MODEL_UNAVAILABLE,
    MSG_NO_MODEL,
    Deps,
    run_job,
)
from aegis.core.errors import ExternalServiceError, SourceUnavailable, ValidationError
from aegis.llm.base import ModelUnavailable
from aegis.llm.fake import ScriptedLLM


def deps(tb: FakeTestbed, store: FakeStore, llm: Any, **kw: Any) -> Deps:
    return Deps(testbed=tb, store=store, llm=llm, **kw)


async def investigate(tb: FakeTestbed, store: FakeStore, llm: Any, **kw: Any) -> None:
    await run_job("investigate", {"run_id": "run_1", "attempt": 1, "learnings": []},
                  deps(tb, store, llm, **kw))


def approved_store(attempt: int = 1, learnings: list[Any] | None = None) -> FakeStore:
    return FakeStore({
        "status": "awaiting_approval", "attempt": attempt, "learnings": learnings or [],
        "patch": {"summary": "Restored the comparison.", "diff": "d", "files": [FILE],
                  "edits": [{"path": FILE, "search": "a < b", "replace": "a > b"}]},
    })


async def test_happy_path_reaches_awaiting_approval_without_applying() -> None:
    tb, store, llm = FakeTestbed(), FakeStore(), ScriptedLLM(happy_script())
    await investigate(tb, store, llm)

    assert store.status_names() == [
        "broken", "detecting", "investigating", "diagnosing", "fixing", "testing",
        "awaiting_approval",
    ]
    assert "broken_at" in store.fields_for("broken")
    assert "detected_at" in store.fields_for("investigating")
    assert ("break_app", True) in tb.calls
    assert "patch_apply" not in tb.names()  # nothing applied without approval

    final = store.fields_for("awaiting_approval")
    assert final["patch"]["diff"].startswith("--- a/worker/Program.cs")  # diff from the test
    assert final["patch"]["files"] == [FILE]
    assert final["patch"]["edits"] == [{"path": FILE, "search": "a < b", "replace": "a > b"}]
    assert final["test_result"]["ok"] is True
    assert final["test_result"]["reproduced"] is True

    diag = store.fields_for("fixing")["diagnosis"]
    assert diag["confidence"] == "high"
    # Sources come from the ledger, not from the model.
    assert [(e["id"], e["source"]) for e in diag["evidence"]] == [
        ("ev_4", "logs:worker"), ("ev_5", f"file:{FILE}")]

    # +1: the breaker's possible model use is charged before the break
    assert store.model_calls == len(llm.calls) + 1 == 7
    kinds = {e["kind"] for e in store.events}
    assert {"stage", "step", "tool", "result", "thought"} <= kinds
    stages = [e["detail"]["stage"] for e in store.events if e["kind"] == "stage"]
    assert stages == ["breaker", "detect", "investigate", "diagnose", "fix", "test"]
    assert store.samples_added > 0


async def test_apply_success_verifies_with_fresh_probe_then_closes() -> None:
    tb = FakeTestbed(probes=[probe(True)], applies=[apply_result(True)])
    store = approved_store()
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))

    assert store.status_names() == ["applying", "verifying", "fixed"]
    fixed = store.fields_for("fixed")
    assert fixed["verification"]["ok"] is True and fixed["verification"]["rolled_back"] is False
    assert fixed["outcome"] == "fixed" and "fixed_at" in fixed
    assert tb.names()[-1] == "close_run"
    assert tb.names().index("patch_apply") < tb.names().index("probe")


async def test_apply_never_claims_fixed_when_the_live_probe_fails() -> None:
    tb = FakeTestbed(probes=[probe(False)], applies=[apply_result(True)])
    store = approved_store(attempt=3)
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert "fixed" not in store.status_names()
    assert store.run["status"] == "failed"
    assert store.run["outcome"] == "fix_failed"
    assert store.run["verification"]["rolled_back"] is True
    assert "rollback" in tb.names() and tb.names()[-1] == "close_run"


async def test_apply_failure_rolls_back_and_second_attempt_fixes() -> None:
    # Apply job 1: the patch applies but the live probe still fails.
    tb = FakeTestbed(
        probes=[probe(False), probe(False), probe(False), probe(True)],
        applies=[apply_result(True), apply_result(True)],
    )
    store = approved_store()
    llm = ScriptedLLM({"investigate": investigate_script_ids(1000),
                       "diagnose": [diagnosis(ids=("ev_1004",))], "fix": fix_script()})
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, llm))

    assert store.status_names()[:2] == ["applying", "verifying"]
    assert "rollback" in tb.names()
    assert "break_app" not in tb.names()  # no new break on a retry
    back = [f for s, f in store.statuses if s == "investigating"][0]
    assert back["attempt"] == 2
    assert back["learnings"][0]["why_failed"].startswith("after applying it the live app")
    assert store.run["status"] == "awaiting_approval"
    # The learnings reach the prompts of attempt 2, as untrusted data.
    assert all("Earlier attempts on this run failed" in c.prompt for c in llm.calls)
    # Evidence ids of attempt 2 do not collide with attempt 1.
    assert store.run["diagnosis"]["evidence"][0]["id"] == "ev_1004"

    # Apply job 2 (after a second approval) succeeds.
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, llm))
    assert store.run["status"] == "fixed"


def investigate_script_ids(offset: int) -> list[Any]:
    script = investigate_script()
    script[2]["final"]["hypotheses"][0]["evidence"] = [f"ev_{offset + 4}"]
    return script


async def test_exhausted_attempts_end_failed_honestly() -> None:
    tb = FakeTestbed(applies=[apply_result(False, build_ok=False)])
    store = approved_store(attempt=3, learnings=[{"attempt": 1}, {"attempt": 2}])
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert store.status_names() == ["applying", "failed"]
    assert store.run["outcome"] == "fix_failed"
    assert "did not build" in store.run["learnings"][-1]["why_failed"]
    assert "probe" not in tb.names()  # nothing to verify when the build failed
    assert tb.names()[-1] == "close_run"


async def test_rollback_failure_stops_further_attempts() -> None:
    tb = FakeTestbed(probes=[probe(False)], rollback_ok=False)
    store = approved_store()
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert store.run["outcome"] == "rollback_failed"
    assert "investigating" not in store.status_names()


async def test_testbed_error_during_apply_triggers_rollback() -> None:
    tb = FakeTestbed()
    tb.errors["patch_apply"] = SourceUnavailable("agent down")
    store = approved_store()
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert "rollback" in tb.names()
    assert store.run["status"] == "failed" and store.run["outcome"] == "error"


@pytest.mark.parametrize("confidence,ids", [("unknown", ("ev_4",)), ("high", ())])
async def test_unknown_or_uncited_diagnosis_fails_honestly(
    confidence: str, ids: tuple[str, ...]
) -> None:
    tb = FakeTestbed()
    store = FakeStore()
    llm = ScriptedLLM({"investigate": investigate_script(),
                       "diagnose": [diagnosis(confidence, ids)]})
    await investigate(tb, store, llm)
    assert store.run["status"] == "failed"
    assert store.run["outcome"] == "unknown"
    assert "instead of guessing" in store.run["error"]
    assert store.run["diagnosis"]["confidence"] == confidence
    assert "patch_test" not in tb.names()
    assert tb.names()[-1] == "close_run"


async def test_fabricated_evidence_id_is_rejected_and_asked_once_more() -> None:
    tb, store = FakeTestbed(), FakeStore()
    llm = ScriptedLLM({"investigate": investigate_script(),
                       "diagnose": [diagnosis(ids=("ev_99", "ev_4")), diagnosis(ids=("ev_4",))],
                       "fix": fix_script()})
    await investigate(tb, store, llm)
    diag_calls = [c for c in llm.calls if c.purpose == "diagnose"]
    assert len(diag_calls) == 2
    assert "ev_99" in diag_calls[1].prompt
    assert any(e["title"] == "Rejected made-up citations" for e in store.events)
    assert [e["id"] for e in store.run["diagnosis"]["evidence"]] == ["ev_4"]
    assert store.run["status"] == "awaiting_approval"


async def test_fabricated_ids_twice_are_dropped_and_the_run_fails() -> None:
    tb, store = FakeTestbed(), FakeStore()
    llm = ScriptedLLM({"investigate": investigate_script(),
                       "diagnose": [diagnosis(ids=("ev_99",)), diagnosis(ids=("ev_77",))]})
    await investigate(tb, store, llm)
    assert store.run["status"] == "failed" and store.run["outcome"] == "unknown"
    assert store.run["diagnosis"]["evidence"] == []


async def test_failed_patch_test_is_fed_back_to_fix_within_the_attempt() -> None:
    tb = FakeTestbed(patch_tests=[ptest(False, build_ok=False), ptest(True)])
    store = FakeStore()
    llm = ScriptedLLM({"investigate": investigate_script(), "diagnose": [diagnosis()],
                       "fix": fix_script("bad text") + fix_script()})
    await investigate(tb, store, llm)
    assert store.run["status"] == "awaiting_approval"
    assert tb.names().count("patch_test") == 2
    fix_prompts = [c.prompt for c in llm.calls if c.purpose == "fix"]
    assert "failed its test" in fix_prompts[2] and "CS1002" in fix_prompts[2]
    # Reproduce happens once per attempt: detect probe + one reproduce probe.
    assert tb.names().count("probe") == 2


async def test_three_failing_patch_tests_end_failed() -> None:
    tb = FakeTestbed(patch_tests=[ptest(False)])
    store = FakeStore()
    llm = ScriptedLLM({"investigate": investigate_script(), "diagnose": [diagnosis()],
                       "fix": fix_script() * 3})
    await investigate(tb, store, llm)
    assert tb.names().count("patch_test") == 3
    assert store.run["outcome"] == "fix_not_passing"
    assert store.run["test_result"]["ok"] is False


async def test_not_reproduced_fails_without_patch_test() -> None:
    tb = FakeTestbed(probes=[probe(False), probe(True)])
    store = FakeStore()
    await investigate(tb, store, ScriptedLLM(happy_script()))
    assert store.run["outcome"] == "not_reproduced"
    assert "patch_test" not in tb.names()


async def test_no_llm_still_breaks_then_fails_honestly() -> None:
    tb, store = FakeTestbed(), FakeStore()
    await investigate(tb, store, None)
    assert ("break_app", True) in tb.calls
    assert store.status_names() == ["broken", "detecting", "investigating", "failed"]
    assert store.run["error"] == MSG_NO_MODEL
    assert store.run["outcome"] == "model_unavailable"


async def test_model_unavailable_fails_with_plain_reason() -> None:
    tb, store = FakeTestbed(), FakeStore()
    llm = ScriptedLLM({"investigate": [ModelUnavailable("down")]})
    await investigate(tb, store, llm)
    assert store.run["status"] == "failed"
    assert store.run["error"] == MSG_MODEL_UNAVAILABLE


async def test_budget_exhaustion_stops_before_the_call_is_made() -> None:
    tb, store = FakeTestbed(), FakeStore(cap=3)  # one unit goes to the breaker reservation
    llm = ScriptedLLM(happy_script())
    await investigate(tb, store, llm)
    assert len(llm.calls) == 2  # the third call was refused before reaching the model
    assert store.run["outcome"] == "model_budget"
    assert store.run["error"] == MSG_BUDGET


async def test_agent_out_of_steps_gives_up_honestly() -> None:
    tb, store = FakeTestbed(), FakeStore()
    step = {"thought": "Reading logs.", "action": "logs", "args": {"service": "worker"}}
    llm = ScriptedLLM({"investigate": [step, step, step]})
    await investigate(tb, store, llm, max_steps=3)
    assert store.run["outcome"] == "agent_gave_up"
    assert "used all 3 of its steps" in store.run["error"]
    assert prompts.LAST_STEP not in llm.calls[0].prompt
    assert prompts.LAST_STEP in llm.calls[2].prompt


async def test_failed_break_ends_the_run() -> None:
    tb, store = FakeTestbed(broken=False), FakeStore()
    await investigate(tb, store, ScriptedLLM({}))
    assert store.run["outcome"] == "break_failed"
    assert "probe" not in tb.names()


async def test_unknown_job_kind_fails_closed() -> None:
    with pytest.raises(ValidationError):
        await run_job("reset", {"run_id": "run_1"}, deps(FakeTestbed(), FakeStore(), None))
    with pytest.raises(ValidationError):
        await run_job("investigate", {}, deps(FakeTestbed(), FakeStore(), None))


async def test_model_wait_events_are_narrated() -> None:
    tb, store = FakeTestbed(), FakeStore()

    class WaitingLLM(ScriptedLLM):
        async def generate_json(self, **kw: Any) -> dict[str, Any]:
            if kw.get("on_wait") is not None and not self.calls:
                await kw["on_wait"](8.2, "rate limited")
            return await super().generate_json(**kw)

    await investigate(tb, store, WaitingLLM(happy_script()))
    waits = [e for e in store.events if e["kind"] == "model_wait"]
    assert waits[0]["message"] == "Waiting for the model (rate limited), retrying in 8 s."


async def test_spent_budget_tells_the_breaker_not_to_use_the_model() -> None:
    tb, store = FakeTestbed(), FakeStore(cap=0)
    await investigate(tb, store, ScriptedLLM(happy_script()))
    assert ("break_app", False) in tb.calls


# --------------------------------------------------------------------------- #
# review fixes                                                                 #
# --------------------------------------------------------------------------- #


async def test_a_run_ended_elsewhere_stops_quietly_without_more_model_calls() -> None:
    tb, store = FakeTestbed(), FakeStore()
    llm = ScriptedLLM(happy_script())
    real_logs = tb.logs

    async def logs_then_reset(service: str, tail: int = 200) -> Any:
        store.run["status"] = "cancelled"  # a reset landed during the tool step
        return await real_logs(service, tail)

    tb.logs = logs_then_reset  # type: ignore[method-assign]
    await investigate(tb, store, llm)
    assert store.run["status"] == "cancelled"  # not overwritten with "failed"
    assert "failed" not in store.status_names()
    assert len(llm.calls) == 1  # no model call after the run ended
    assert "patch_test" not in tb.names()


async def test_samples_failure_after_fixed_keeps_fixed_and_still_closes() -> None:
    tb = FakeTestbed(probes=[probe(True)], applies=[apply_result(True)])
    tb.errors["samples"] = SourceUnavailable("agent blip")
    store = approved_store()
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert store.run["status"] == "fixed" and store.status_names()[-1] == "fixed"
    assert tb.names()[-1] == "close_run"


async def test_any_exception_after_apply_starts_triggers_rollback() -> None:
    tb = FakeTestbed()
    tb.errors["patch_apply"] = RuntimeError("defect")
    store = approved_store()
    with pytest.raises(RuntimeError):
        await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert "rollback" in tb.names()
    assert store.run["status"] == "failed" and store.run["outcome"] == "error"


@pytest.mark.parametrize("rollback_raises", [False, True])
async def test_a_failed_rollback_after_an_apply_error_ends_rollback_failed(
    rollback_raises: bool,
) -> None:
    tb = FakeTestbed(rollback_ok=False)
    tb.errors["patch_apply"] = SourceUnavailable("agent down")
    if rollback_raises:
        tb.errors["rollback"] = SourceUnavailable("still down")
    store = approved_store()
    await run_job("apply", {"run_id": "run_1"}, deps(tb, store, ScriptedLLM({})))
    assert store.run["outcome"] == "rollback_failed"
    assert "live code may still be changed" in store.run["error"]
    assert store.status_names().count("failed") == 1


async def test_a_failed_break_job_ends_break_failed() -> None:
    tb, store = FakeTestbed(), FakeStore()
    tb.errors["break_app"] = ExternalServiceError(
        "testbed job break failed: no verified break after 6 attempts",
        code="TESTBED_JOB_FAILED", retryable=False)
    await investigate(tb, store, ScriptedLLM({}))
    assert store.run["outcome"] == "break_failed"
    assert store.run["error"] == MSG_BREAK_FAILED
    assert "probe" not in tb.names()
