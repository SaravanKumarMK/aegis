"""Fix: turn a diagnosis into exact search/replace edits.

The model may read code but has no write tool. Its edits are validated against
the wire contract here and only ever reach the testbed through ``patch_test``
(and, after a human approves, ``patch_apply``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from aegis.agents import prompts
from aegis.agents.investigate import learnings_block
from aegis.agents.loop import Narrator, first_sentences, run_tool_loop
from aegis.agents.tools import Toolbox, wrap_untrusted
from aegis.contracts.testbed import Edit
from aegis.llm.base import LLM


@dataclass(frozen=True)
class FixProposal:
    summary: str
    edits: list[Edit]
    problem: str | None = None  # why the proposal is unusable, if it is


def parse_edits(final: dict[str, Any]) -> FixProposal:
    summary = first_sentences(final.get("summary", ""), 600)
    raw = final.get("edits")
    if not isinstance(raw, list) or not raw:
        return FixProposal(summary, [], "The proposal contained no edits.")
    if len(raw) > 10:
        return FixProposal(summary, [], "The proposal had more than 10 edits.")
    try:
        edits = [Edit.model_validate(e) for e in raw]
    except ValidationError as exc:
        return FixProposal(summary, [], f"The edits were malformed ({exc.error_count()} errors).")
    return FixProposal(summary, edits)


async def propose_fix(
    llm: LLM,
    toolbox: Toolbox,
    narrator: Narrator,
    diagnosis: dict[str, Any],
    feedback: list[str],
    learnings: list[Any],
    max_steps: int,
) -> FixProposal:
    await narrator.say(
        "fix", "step", "Writing a fix" if not feedback else "Revising the fix",
        "Reading the suspect code and writing the smallest change that removes the fault."
        if not feedback else "The last fix did not pass its test, so it is being revised.",
    )
    task = "\n\n".join(p for p in (
        prompts.FIX_TASK,
        "Diagnosis (written by the Diagnose agent):\n"
        + wrap_untrusted("diagnosis", json.dumps(diagnosis)[:4000]),
        learnings_block(learnings),
        *(
            "An earlier fix in this attempt failed its test:\n" + wrap_untrusted("test-feedback", f)
            for f in feedback[-2:]
        ),
    ) if p)
    final = await run_tool_loop(
        llm=llm, toolbox=toolbox, narrator=narrator, agent="fix", task=task,
        final_schema=prompts.FIX_FINAL, max_steps=max_steps,
    )
    proposal = parse_edits(final)
    files = sorted({e.path for e in proposal.edits})
    await narrator.say(
        "fix", "result", "Proposed a fix" if proposal.problem is None else "The fix was unusable",
        proposal.problem or proposal.summary or "A fix was proposed.",
        {"files": files, "edits": len(proposal.edits)},
    )
    return proposal
