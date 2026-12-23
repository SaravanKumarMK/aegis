"""Investigate: read logs and code, form hypotheses, test them against evidence."""

from __future__ import annotations

from typing import Any

from aegis.agents import prompts
from aegis.agents.detect import Detection
from aegis.agents.loop import Narrator, first_sentences, run_tool_loop
from aegis.agents.tools import Toolbox, wrap_untrusted
from aegis.llm.base import LLM


def learnings_block(learnings: list[Any]) -> str:
    """Earlier attempts, as untrusted data: they quote probe and build output."""
    if not learnings:
        return ""
    lines = []
    for item in learnings[-5:]:
        if isinstance(item, dict):
            lines.append(
                f"Attempt {item.get('attempt')}: tried {item.get('tried')!s} "
                f"(files {item.get('files')}); it failed because {item.get('why_failed')!s}"
            )
        else:
            lines.append(str(item))
    return (
        "Earlier attempts on this run failed. Do not repeat them; use what they showed.\n"
        + wrap_untrusted("previous-attempts", "\n".join(lines))
    )


async def investigate(
    llm: LLM,
    toolbox: Toolbox,
    narrator: Narrator,
    detection: Detection,
    learnings: list[Any],
    max_steps: int,
) -> dict[str, Any]:
    await narrator.say(
        "investigate", "step", "Looking for the cause",
        "Reading logs and code to form and test hypotheses about what changed.",
    )
    task = "\n\n".join(
        p for p in (prompts.INVESTIGATE_TASK, "Symptoms:\n" + detection.prompt_block(),
                    learnings_block(learnings)) if p
    )
    findings = await run_tool_loop(
        llm=llm, toolbox=toolbox, narrator=narrator, agent="investigate", task=task,
        final_schema=prompts.INVESTIGATE_FINAL, max_steps=max_steps,
    )
    hyps = findings.get("hypotheses")
    for h in hyps if isinstance(hyps, list) else []:
        if not isinstance(h, dict):
            continue
        verdict = str(h.get("verdict", "untested"))
        title = {"supported": "Hypothesis supported", "ruled_out": "Hypothesis ruled out"}.get(
            verdict, "Hypothesis left open"
        )
        await narrator.say(
            "investigate", "result", title, first_sentences(h.get("statement", "")),
            {"verdict": verdict, "evidence": h.get("evidence", [])},
        )
    await narrator.say(
        "investigate", "result", "Investigation summary",
        first_sentences(findings.get("summary", "")) or "The investigation finished.",
        {"suspect_service": findings.get("suspect_service"),
         "suspect_file": findings.get("suspect_file")},
    )
    return findings
