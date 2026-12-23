"""Detect: what is failing for users, and which containers look unhealthy.

Deterministic on purpose: a probe, the background samples and container
metrics already answer "is it broken and where does it hurt", and spending a
free-tier model call on that would buy nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from aegis.agents.loop import Narrator
from aegis.agents.ports import RunStore, TestbedAPI
from aegis.agents.tools import (
    EvidenceLedger,
    render_metrics,
    render_probe,
    render_samples,
    unhealthy_services,
    wrap_untrusted,
)
from aegis.contracts.testbed import ProbeResult

SAMPLE_WINDOW_S = 300.0


@dataclass(frozen=True)
class Detection:
    failing_steps: list[str]
    unhealthy: list[str]
    probe: ProbeResult
    evidence_ids: list[str]

    def prompt_block(self) -> str:
        text = (
            f"Failing user journey steps: {', '.join(self.failing_steps) or 'none'}\n"
            f"Containers that look unhealthy: {', '.join(self.unhealthy) or 'none'}\n"
            f"Evidence: {', '.join(self.evidence_ids)}"
        )
        return wrap_untrusted("detect", text)


async def detect(
    testbed: TestbedAPI, store: RunStore, ledger: EvidenceLedger, narrator: Narrator, run_id: str
) -> Detection:
    await narrator.say(
        "detect", "step", "Checking the app like a user would",
        "Running the user journey and reading recent health checks and container status.",
    )
    probe = await testbed.probe()
    p_summary, p_text = render_probe(probe)
    ev_probe = ledger.add("probe", p_summary, p_text)

    samples = await testbed.samples(since=time.time() - SAMPLE_WINDOW_S)
    await store.add_samples(run_id, samples)
    s_summary, s_text = render_samples(samples)
    ev_samples = ledger.add("samples", s_summary, s_text)

    metrics = await testbed.metrics()
    m_summary, m_text = render_metrics(metrics)
    ev_metrics = ledger.add("metrics", m_summary, m_text)

    failing = probe.failed_steps()
    if not failing:
        # The live probe passed; an intermittent fault still shows in the samples.
        seen: dict[str, None] = {}
        for s in samples.samples:
            for step in s.failed:
                seen[step] = None
        failing = list(seen)
    unhealthy = unhealthy_services(metrics)

    det = Detection(failing, unhealthy, probe, [ev_probe.id, ev_samples.id, ev_metrics.id])
    if failing:
        steps = ", ".join(f"'{s}'" for s in failing)
        health = (
            f" These containers look unhealthy: {', '.join(unhealthy)}."
            if unhealthy else " Every container is still running, so the fault is likely in "
            "the code's behaviour rather than a crash."
        )
        message = f"Users are affected: the step {steps} fails.{health}"
    else:
        message = "Every user journey step passes and the recent checks are clean."
    await narrator.say(
        "detect", "result", "Found the symptom" if failing else "No symptom found", message,
        {"failing_steps": failing, "unhealthy": unhealthy, "evidence": det.evidence_ids},
    )
    return det
