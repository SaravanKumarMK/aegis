"""Diagnose: one root cause with cited evidence and a confidence level.

Citations are checked by code against the ledger, not trusted. Unknown ids are
rejected and the model is asked once more; whatever is still unknown after that
is dropped. The orchestrator ends the run if nothing valid is left or the
confidence is ``unknown``.
"""

from __future__ import annotations

import json
from typing import Any

from aegis.agents import prompts
from aegis.agents.detect import Detection
from aegis.agents.investigate import learnings_block
from aegis.agents.loop import Narrator, first_sentences
from aegis.agents.tools import EvidenceLedger, wrap_untrusted
from aegis.llm.base import LLM

_CONFIDENCE = ("high", "medium", "low", "unknown")


def _evidence_block(ledger: EvidenceLedger) -> str:
    return "\n".join(
        f"[{ev.id}] {wrap_untrusted(ev.source, ev.summary + chr(10) + ev.excerpt[:1500])}"
        for ev in ledger.all()
    )


def _cited(reply: dict[str, Any]) -> list[dict[str, Any]]:
    items = reply.get("evidence")
    return [e for e in items if isinstance(e, dict)] if isinstance(items, list) else []


def _invalid_ids(reply: dict[str, Any], ledger: EvidenceLedger) -> list[str]:
    return [str(e.get("id")) for e in _cited(reply) if str(e.get("id")) not in ledger]


def normalise(reply: dict[str, Any], ledger: EvidenceLedger) -> dict[str, Any]:
    """The stored shape. ``source`` comes from the ledger, never from the model."""
    evidence = []
    seen: set[str] = set()
    for e in _cited(reply):
        ev = ledger.get(str(e.get("id")))
        if ev is None or ev.id in seen:
            continue
        seen.add(ev.id)
        evidence.append({
            "id": ev.id,
            "summary": first_sentences(e.get("summary") or ev.summary, 240),
            "source": ev.source,
        })
    confidence = str(reply.get("confidence", "unknown")).lower()
    return {
        "root_cause": first_sentences(reply.get("root_cause", ""), 400),
        "service": str(reply.get("service", ""))[:64],
        "file": str(reply.get("file", ""))[:300],
        "explanation": first_sentences(reply.get("explanation", ""), 900),
        "confidence": confidence if confidence in _CONFIDENCE else "unknown",
        "evidence": evidence,
    }


async def diagnose(
    llm: LLM,
    ledger: EvidenceLedger,
    narrator: Narrator,
    detection: Detection,
    findings: dict[str, Any],
    learnings: list[Any],
) -> dict[str, Any]:
    await narrator.say(
        "diagnose", "step", "Weighing the evidence",
        "Deciding on one root cause, and only if the evidence supports it.",
    )
    base = "\n\n".join(p for p in (
        prompts.DIAGNOSE_TASK,
        "Symptoms:\n" + detection.prompt_block(),
        # Model output distilled from testbed text is still testbed-derived.
        "Investigation findings (written by the Investigate agent):\n"
        + wrap_untrusted("investigate-findings", json.dumps(findings)[:6000]),
        learnings_block(learnings),
        "Evidence you may cite:\n" + _evidence_block(ledger),
    ) if p)
    hook = narrator.wait_hook("diagnose")
    reply = await llm.generate_json(
        system=prompts.SYSTEM, prompt=base, schema=prompts.DIAGNOSIS, purpose="diagnose",
        on_wait=hook,
    )
    invalid = _invalid_ids(reply, ledger)
    if invalid:
        await narrator.say(
            "diagnose", "step", "Rejected made-up citations",
            f"The diagnosis cited evidence that does not exist ({', '.join(invalid[:5])}), "
            "so it was sent back once to cite only real evidence.",
            {"invalid_ids": invalid[:20]},
        )
        reply = await llm.generate_json(
            system=prompts.SYSTEM,
            prompt=base + "\n\nYour previous answer cited ids that do not exist: "
            + ", ".join(invalid[:20]) + ". Cite only ids from the evidence list above.",
            schema=prompts.DIAGNOSIS, purpose="diagnose", on_wait=hook,
        )
        still = _invalid_ids(reply, ledger)
        if still:
            await narrator.say(
                "diagnose", "step", "Dropped citations that do not exist",
                f"{len(still)} citation(s) still pointed at missing evidence and were removed.",
                {"invalid_ids": still[:20]},
            )
    return normalise(reply, ledger)
