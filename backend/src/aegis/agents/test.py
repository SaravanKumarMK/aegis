"""Test: reproduce the failure first, then test the patch in isolation.

Deterministic; no model. ``patch_test`` builds the patched service in a
restricted candidate project on the testbed host and probes it there, so the
live app is untouched.
"""

from __future__ import annotations

from aegis.agents.detect import Detection
from aegis.agents.loop import Narrator
from aegis.agents.ports import TestbedAPI
from aegis.agents.tools import clip, wrap_untrusted
from aegis.contracts.testbed import Edit, PatchTestResult, ProbeResult


async def reproduce(
    testbed: TestbedAPI, narrator: Narrator, detection: Detection
) -> tuple[bool, ProbeResult]:
    probe = await testbed.probe()
    still = sorted(set(probe.failed_steps()) & set(detection.failing_steps))
    if still:
        message = (
            f"A fresh check fails on {', '.join(repr(s) for s in still)} again, so the problem "
            "is real and a fix can be judged against it."
        )
    else:
        message = "A fresh check no longer fails on the step Detect saw."
    await narrator.say(
        "test", "result", "Reproduced the failure" if still else "Could not reproduce",
        message, {"reproduced": bool(still), "failing_now": probe.failed_steps()},
    )
    return bool(still), probe


def passed(result: PatchTestResult) -> bool:
    return result.ok and result.applied and result.build_ok


async def run_patch_test(
    testbed: TestbedAPI, narrator: Narrator, run_id: str, edits: list[Edit]
) -> PatchTestResult:
    await narrator.say(
        "test", "step", "Testing the fix in a sealed copy",
        "Building the patched service in an isolated copy and running the user journey "
        "against it. The live app is not touched.",
    )
    result = await testbed.patch_test(run_id, edits)
    if passed(result):
        message = "The patched copy built and every user journey step passed."
    elif not result.applied:
        message = "The edits did not match the current code, so they could not be applied."
    elif not result.build_ok:
        message = "The patched service did not build."
    else:
        failed = result.probe_after.failed_steps() if result.probe_after else []
        message = (
            f"The patched copy still fails on {', '.join(failed)}." if failed
            else "The patched copy did not pass its checks."
        )
    await narrator.say(
        "test", "result",
        "The fix passed its test" if passed(result) else "The fix failed its test",
        message,
        {"ok": passed(result), "applied": result.applied, "build_ok": result.build_ok,
         "tests": [t.model_dump(mode="json") for t in result.tests]},
    )
    return result


def failure_feedback(result: PatchTestResult) -> str:
    lines = [f"applied={result.applied} build_ok={result.build_ok}"]
    if result.probe_after is not None:
        lines += [
            f"probe step {s.name}: {'ok' if s.ok else 'FAILED'} {s.detail}"
            for s in result.probe_after.steps
        ]
    lines += [f"test {t.name}: {'ok' if t.ok else 'FAILED'} {t.detail}" for t in result.tests]
    if result.build_log_tail:
        lines.append("build log tail:\n" + clip(result.build_log_tail, 2500, keep="tail"))
    return wrap_untrusted("patch-test", "\n".join(lines))
