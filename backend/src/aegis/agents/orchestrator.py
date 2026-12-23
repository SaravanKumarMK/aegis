"""Run orchestration: the two agent job kinds.

``investigate {run_id, attempt, learnings}``
    break (attempt 1 only) -> detect -> investigate -> diagnose -> fix -> test
    -> ``awaiting_approval``. Nothing is applied to the live app.

``apply {run_id}`` (only after a human approved; the API sets ``approved_at``)
    apply -> verify with a fresh probe -> ``fixed``; otherwise roll back, record
    what was learned and investigate again (attempt + 1) until
    ``max_fix_attempts``, then ``failed``.

The model proposes; this module decides. Success is only ever declared from a
probe that passed after the patch was applied.
"""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aegis.agents.detect import Detection, detect
from aegis.agents.diagnose import diagnose
from aegis.agents.fix import propose_fix
from aegis.agents.investigate import investigate
from aegis.agents.loop import TERMINAL_STATUSES, AgentGaveUp, Narrator, RunEnded, ensure_live
from aegis.agents.ports import RunStore, TestbedAPI
from aegis.agents.test import failure_feedback, passed, reproduce, run_patch_test
from aegis.agents.tools import CODE_TOOLS, EvidenceLedger, Toolbox
from aegis.contracts.testbed import Edit, PatchTestResult, RollbackResult
from aegis.core.errors import AegisError, ExternalServiceError, ValidationError
from aegis.core.logging import get_logger
from aegis.llm.base import LLM, ModelBudgetExhausted, ModelUnavailable
from aegis.llm.budget import BudgetedLLM

log = get_logger(__name__)

FIX_RETRIES_PER_ATTEMPT = 2
_EVIDENCE_IDS_PER_ATTEMPT = 1000

MSG_MODEL_UNAVAILABLE = (
    "The model is unavailable right now, so the agents stopped rather than guess."
)
MSG_NO_MODEL = (
    "The model is unavailable right now (no model key is configured), so the agents stopped "
    "rather than guess."
)
MSG_BUDGET = (
    "The agents used up their model budget for this run, so they stopped rather than guess."
)
MSG_BREAK_FAILED = (
    "The breaker could not produce a fault that it could verify, so there is nothing "
    "to investigate."
)
MSG_ROLLBACK_FAILED = (
    "Applying the fix failed part-way and the rollback did not complete, so the live code "
    "may still be changed. Reset the demo to restore clean code."
)


@dataclass
class Deps:
    testbed: TestbedAPI
    store: RunStore
    llm: LLM | None
    max_fix_attempts: int = 3
    max_steps: int = 12


# Raised once the run is terminal, by this module or by someone else.
_RunEnded = RunEnded


class _LiveCounter:
    """Charges a model call only while the run is live, so a run cancelled or
    rejected elsewhere stops before its next model call."""

    def __init__(self, store: RunStore, run_id: str) -> None:
        self._store = store
        self._run_id = run_id

    async def count_model_call(self, run_id: str) -> int:
        await ensure_live(self._store, self._run_id)
        return await self._store.count_model_call(run_id)


def _now() -> datetime:
    return datetime.now(UTC)


async def run_job(kind: str, payload: dict, deps: Deps) -> None:
    run_id = str(payload.get("run_id", ""))
    if not run_id:
        raise ValidationError("job payload has no run_id")
    if kind == "investigate":
        attempt = int(payload.get("attempt", 1) or 1)
        learnings = list(payload.get("learnings") or [])
        await _guarded(deps, run_id, _investigate_flow(deps, run_id, attempt, learnings))
    elif kind == "apply":
        await _guarded(deps, run_id, _apply_flow(deps, run_id))
    else:
        raise ValidationError(f"unknown agent job kind {kind!r}")


async def _guarded(deps: Deps, run_id: str, flow: Coroutine[Any, Any, None]) -> None:
    """Every way a flow can stop ends the run honestly in a terminal status."""
    try:
        await flow
    except _RunEnded:
        return
    except ModelBudgetExhausted:
        await _fail(deps, run_id, "model_budget", MSG_BUDGET)
    except ModelUnavailable as exc:
        msg = MSG_NO_MODEL if exc.code == "NO_MODEL" else MSG_MODEL_UNAVAILABLE
        await _fail(deps, run_id, "model_unavailable", msg)
    except AgentGaveUp as exc:
        await _fail(deps, run_id, "agent_gave_up", exc.message)
    except AegisError as exc:
        log.error("run stopped", run_id=run_id, code=exc.code, error=exc.message)
        await _fail(
            deps, run_id, "error",
            f"The demo services stopped answering, so the run stopped ({exc.code}).",
        )
    except Exception:
        # A defect, not an expected failure: record it honestly, then let the
        # runner see the traceback.
        await _fail(deps, run_id, "error", "Something went wrong inside Aegis, so the run stopped.")
        raise


async def _fail(deps: Deps, run_id: str, outcome: str, message: str, **fields: Any) -> None:
    # Cancelled or rejected meanwhile: that outcome stands; do not overwrite it.
    if (await deps.store.get_run(run_id)).get("status") in TERMINAL_STATUSES:
        log.info("run already ended elsewhere; leaving its outcome", run_id=run_id)
        return
    await deps.store.add_event(
        run_id, agent="system", kind="error", title="The run stopped", message=message,
        detail={"outcome": outcome},
    )
    await deps.store.set_status(run_id, "failed", outcome=outcome, error=message, **fields)
    await _close(deps, run_id)


async def _close(deps: Deps, run_id: str) -> None:
    try:
        await deps.testbed.close_run(run_id)
    except AegisError as exc:
        # The run is already terminal; a failed close only delays "What we broke".
        log.warning("close_run failed", run_id=run_id, code=exc.code)


async def _rollback(deps: Deps, run_id: str) -> RollbackResult:
    """Roll back; a rollback that raised did not complete, so it reads as not done."""
    try:
        return await deps.testbed.rollback(run_id)
    except Exception as exc:  # noqa: BLE001 - reported as rolled_back=False
        log.error("rollback failed", run_id=run_id, error_type=type(exc).__name__)
        return RollbackResult(rolled_back=False)


async def _best_effort_rollback(deps: Deps, run_id: str) -> bool:
    return (await _rollback(deps, run_id)).rolled_back


async def _stage(n: Narrator, agent: str, label: str) -> None:
    await n.say(agent, "stage", label, f"{label} started.", {"stage": agent})


# --------------------------------------------------------------------------- #
# investigate                                                                  #
# --------------------------------------------------------------------------- #


async def _break(deps: Deps, n: Narrator, run_id: str) -> None:
    await _stage(n, "breaker", "Break")
    await n.say(
        "breaker", "step", "Breaking the app",
        "Introducing one hidden fault into a random service. The agents are not told where.",
    )
    # The breaker may ask the model to invent the bug. Charge that to the run and
    # the day first; once either cap is spent the breaker uses mutations only.
    try:
        await _LiveCounter(deps.store, run_id).count_model_call(run_id)
        allow_llm = True
    except ModelUnavailable:
        allow_llm = False
    try:
        result = await deps.testbed.break_app(run_id, allow_llm=allow_llm)
    except ExternalServiceError as exc:
        # The break job ran and failed (``BreakFailed`` on the agent): no
        # verified fault, which is the honest ``break_failed``, not an outage.
        if exc.code != "TESTBED_JOB_FAILED":
            raise
        log.warning("break job failed", run_id=run_id, error=exc.message)
        result = {"broken": False}
    if not result.get("broken"):
        await _fail(deps, run_id, "break_failed", MSG_BREAK_FAILED)
        raise _RunEnded
    await deps.store.set_status(run_id, "broken", broken_at=_now())
    await n.say(
        "breaker", "result", "The app is broken",
        "A fault is in place and a user journey now fails. The agents start from the symptoms.",
        {"attempts": result.get("attempts")},
    )


async def _investigate_flow(
    deps: Deps, run_id: str, attempt: int, learnings: list[Any]
) -> None:
    n = Narrator(deps.store, run_id)
    if attempt == 1:
        await _break(deps, n, run_id)
        await deps.store.set_status(run_id, "detecting")
    else:
        await n.say(
            "system", "step", f"Starting attempt {attempt}",
            "The previous fix was rolled back. The agents look again, using what it showed.",
            {"attempt": attempt},
        )

    ledger = EvidenceLedger(start=(attempt - 1) * _EVIDENCE_IDS_PER_ATTEMPT)
    await _stage(n, "detect", "Detect")
    det = await detect(deps.testbed, deps.store, ledger, n, run_id)
    if not det.failing_steps:
        await _fail(
            deps, run_id, "not_detected",
            "Every check passes, so the agents found no failure to investigate.",
        )
        raise _RunEnded
    await deps.store.set_status(
        run_id, "investigating", **({"detected_at": _now()} if attempt == 1 else {})
    )
    if deps.llm is None:
        raise ModelUnavailable("no model configured", code="NO_MODEL")
    llm = BudgetedLLM(deps.llm, _LiveCounter(deps.store, run_id), run_id)

    await _stage(n, "investigate", "Investigate")
    findings = await investigate(
        llm, Toolbox(deps.testbed, ledger), n, det, learnings, deps.max_steps
    )

    await deps.store.set_status(run_id, "diagnosing")
    await _stage(n, "diagnose", "Diagnose")
    diagnosis = await diagnose(llm, ledger, n, det, findings, learnings)
    if diagnosis["confidence"] == "unknown" or not diagnosis["evidence"]:
        why = (
            "the agents were not confident of any cause"
            if diagnosis["confidence"] == "unknown"
            else "no claim was backed by real evidence"
        )
        await n.say("diagnose", "result", "Could not find the cause",
                    f"Stopping honestly: {why}. Guessing could make things worse.")
        await _fail(
            deps, run_id, "unknown",
            f"The agents could not identify the cause with evidence ({why}), so they stopped "
            "instead of guessing.",
            diagnosis=diagnosis,
        )
        raise _RunEnded
    await n.say(
        "diagnose", "result", f"Root cause ({diagnosis['confidence']} confidence)",
        diagnosis["root_cause"] or diagnosis["explanation"],
        {"service": diagnosis["service"], "file": diagnosis["file"],
         "evidence": [e["id"] for e in diagnosis["evidence"]]},
    )
    await deps.store.set_status(run_id, "fixing", diagnosis=diagnosis)
    await _fix_and_test(deps, n, llm, run_id, ledger, det, diagnosis, learnings)


async def _fix_and_test(
    deps: Deps,
    n: Narrator,
    llm: LLM,
    run_id: str,
    ledger: EvidenceLedger,
    det: Detection,
    diagnosis: dict[str, Any],
    learnings: list[Any],
) -> None:
    code_tools = Toolbox(deps.testbed, ledger, CODE_TOOLS)
    feedback: list[str] = []
    reproduced: bool | None = None
    probe_before = det.probe
    last: PatchTestResult | None = None
    for round_no in range(FIX_RETRIES_PER_ATTEMPT + 1):
        if round_no:
            await deps.store.set_status(run_id, "fixing")
        await _stage(n, "fix", "Fix")
        proposal = await propose_fix(
            llm, code_tools, n, diagnosis, feedback, learnings, deps.max_steps
        )
        await deps.store.set_status(run_id, "testing")
        await _stage(n, "test", "Test")
        if reproduced is None:
            reproduced, probe_before = await reproduce(deps.testbed, n, det)
            if not reproduced:
                await _fail(
                    deps, run_id, "not_reproduced",
                    "The failure no longer shows up on a fresh check, so no fix can be proven "
                    "against it.",
                )
                raise _RunEnded
        if proposal.problem is not None:
            feedback.append(proposal.problem)
            continue
        last = await run_patch_test(deps.testbed, n, run_id, proposal.edits)
        if not passed(last):
            feedback.append(failure_feedback(last))
            continue

        files = sorted({e.path for e in proposal.edits})
        await deps.store.set_status(
            run_id, "awaiting_approval",
            # ``edits`` rides inside ``patch`` so the apply job applies exactly
            # what was tested; the API need not show it.
            patch={"summary": proposal.summary, "diff": last.diff, "files": files,
                   "edits": [e.model_dump() for e in proposal.edits]},
            test_result={
                "ok": True, "build_ok": last.build_ok,
                "probe_before": (last.probe_before or probe_before).model_dump(mode="json"),
                "probe_after": last.probe_after.model_dump(mode="json")
                if last.probe_after else None,
                "tests": [t.model_dump(mode="json") for t in last.tests],
                "reproduced": True,
            },
        )
        await n.say(
            "approve", "step", "Waiting for your approval",
            "The fix passed its test. Nothing changes in the live app until you approve it.",
            {"files": files},
        )
        return

    fields: dict[str, Any] = {}
    if last is not None:
        fields["test_result"] = {
            "ok": False, "build_ok": last.build_ok,
            "probe_before": probe_before.model_dump(mode="json"),
            "probe_after": last.probe_after.model_dump(mode="json") if last.probe_after else None,
            "tests": [t.model_dump(mode="json") for t in last.tests],
            "reproduced": bool(reproduced),
        }
    await _fail(
        deps, run_id, "fix_not_passing",
        f"None of the {FIX_RETRIES_PER_ATTEMPT + 1} fixes the agents wrote passed its test, "
        "so nothing was offered for approval.",
        **fields,
    )
    raise _RunEnded


# --------------------------------------------------------------------------- #
# apply                                                                        #
# --------------------------------------------------------------------------- #


async def _apply_flow(deps: Deps, run_id: str) -> None:
    n = Narrator(deps.store, run_id)
    run = await deps.store.get_run(run_id)
    attempt = int(run.get("attempt") or 1)
    learnings = list(run.get("learnings") or [])
    patch = run.get("patch") or {}
    try:
        edits = [Edit.model_validate(e) for e in patch.get("edits") or []]
    except ValueError:
        edits = []
    if not edits:
        await _fail(deps, run_id, "error", "There is no tested fix to apply, so nothing changed.")
        return

    await deps.store.set_status(run_id, "applying")
    await _stage(n, "apply", "Apply")
    await n.say(
        "apply", "step", "Applying the approved fix",
        "Changing the live code and rebuilding the affected service.",
        {"files": patch.get("files", [])},
    )
    verification: dict[str, Any] = {}
    try:
        applied = await deps.testbed.patch_apply(run_id, edits)
        probe_after = None
        if applied.ok and applied.applied and applied.build_ok:
            await deps.store.set_status(run_id, "verifying")
            await _stage(n, "verify", "Verify")
            probe_after = await deps.testbed.probe()
        if probe_after is not None and probe_after.ok:
            verification = {"ok": True, "probe_after": probe_after.model_dump(mode="json"),
                            "rolled_back": False}
            await deps.store.set_status(
                run_id, "fixed", fixed_at=_now(), verification=verification, outcome="fixed"
            )
    except Exception:
        # Anything between the first live change and a recorded outcome may
        # leave the live code half-changed: put it back before reporting.
        if not await _best_effort_rollback(deps, run_id):
            await _fail(deps, run_id, "rollback_failed", MSG_ROLLBACK_FAILED)
        raise  # ``_guarded`` records it, or leaves the rollback_failed above standing

    why: str
    if probe_after is not None:
        if probe_after.ok:
            # Fixed is recorded; nothing below may change that outcome.
            try:
                samples = await deps.testbed.samples(since=probe_after.at - 60)
                await deps.store.add_samples(run_id, samples)
            except Exception as exc:  # noqa: BLE001 - the chart is optional, the fix is not
                log.warning("samples after fix unavailable", run_id=run_id,
                            error_type=type(exc).__name__)
            await n.say(
                "verify", "result", "Fixed",
                "A fresh check of the live app passes every user journey step.",
                {"probe_after": verification["probe_after"]},
            )
            await _close(deps, run_id)
            return
        failed = ", ".join(probe_after.failed_steps())
        why = f"after applying it the live app still failed on {failed}"
    elif not applied.applied:
        why = "the edits no longer matched the live code"
    elif not applied.build_ok:
        why = "the service did not build with the fix applied"
    else:
        why = "the testbed reported the apply as unsuccessful"

    await n.say("verify", "result", "The fix did not hold",
                f"Rolling back, because {why}.", {"reason": why})
    rb = await _rollback(deps, run_id)
    shown = probe_after or rb.probe_after  # what the fix did, else the state after rollback
    verification = {
        "ok": False,
        "probe_after": shown.model_dump(mode="json") if shown else None,
        "rolled_back": rb.rolled_back,
    }
    learnings.append({
        "attempt": attempt, "tried": patch.get("summary", ""),
        "files": patch.get("files", []), "why_failed": why,
    })
    if not rb.rolled_back:
        await _fail(
            deps, run_id, "rollback_failed",
            f"The fix did not hold ({why}) and the rollback did not complete, so the live "
            "code may still be changed. Reset the demo to restore clean code.",
            verification=verification, learnings=learnings,
        )
        return
    await n.say("apply", "result", "Rolled back",
                "The live code is back to how it was before the fix.")
    if attempt >= deps.max_fix_attempts:
        await _fail(
            deps, run_id, "fix_failed",
            f"The agents tried {attempt} fix(es) and none held in the live app, so they "
            "stopped. Every change was rolled back.",
            verification=verification, learnings=learnings,
        )
        return
    await deps.store.set_status(
        run_id, "investigating", attempt=attempt + 1, learnings=learnings,
        verification=verification,
    )
    await _investigate_flow(deps, run_id, attempt + 1, learnings)
