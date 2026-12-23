"""The shared bounded tool loop and the timeline narrator.

The model proposes one tool call per turn; deterministic code runs it, records
the evidence and narrates the step. The loop ends on a ``final`` answer or when
the step budget is spent, which is a typed failure, never a made-up answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from aegis.agents import prompts
from aegis.agents.ports import RunStore
from aegis.agents.tools import ARGS_SCHEMA, Toolbox, clip
from aegis.core.errors import AegisError
from aegis.llm.base import LLM, WaitHook


class AgentGaveUp(AegisError):
    """An agent spent its steps without an answer. The run ends honestly."""

    code = "AGENT_GAVE_UP"


class RunEnded(Exception):
    """The run is already terminal (ended here, or cancelled or rejected
    elsewhere). Deliberately not an ``AegisError``: nothing records it again."""


# Mirrors ``aegis.domain.TERMINAL``; the agents may not import the domain layer.
TERMINAL_STATUSES = frozenset({"fixed", "failed", "rejected", "cancelled"})


async def ensure_live(store: RunStore, run_id: str) -> None:
    """Raise ``RunEnded`` if someone else ended the run, so no further model
    call or tool step is spent on it."""
    run = await store.get_run(run_id)
    if run.get("status") in TERMINAL_STATUSES:
        raise RunEnded


@dataclass(frozen=True)
class Narrator:
    store: RunStore
    run_id: str

    async def say(
        self,
        agent: str,
        kind: str,
        title: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        return await self.store.add_event(
            self.run_id, agent=agent, kind=kind, title=clip(title, 120),
            message=clip(message, 600), detail=detail,
        )

    def wait_hook(self, agent: str) -> WaitHook:
        async def _on_wait(seconds: float, reason: str) -> None:
            secs = max(1, round(seconds))
            await self.say(
                agent, "model_wait", "Waiting for the model",
                f"Waiting for the model ({reason}), retrying in {secs} s.",
                {"seconds": round(seconds, 2), "reason": reason},
            )

        return _on_wait


def first_sentences(text: str, limit: int = 300) -> str:
    text = " ".join(str(text).split())
    return clip(text, limit)


async def run_tool_loop(
    *,
    llm: LLM,
    toolbox: Toolbox,
    narrator: Narrator,
    agent: str,
    task: str,
    final_schema: dict[str, Any],
    max_steps: int,
) -> dict[str, Any]:
    schema = prompts.step_schema(toolbox.allowed, ARGS_SCHEMA, final_schema)
    header = f"{task}\n\n{prompts.loop_format(toolbox.help_text())}"
    transcript: list[str] = []
    for step in range(1, max_steps + 1):
        last = step == max_steps
        parts = [header, "Work so far:", *(transcript or ["(nothing yet)"])]
        left = f"Steps left after this one: {max_steps - step}."
        parts.append(prompts.LAST_STEP if last else left)
        reply = await llm.generate_json(
            system=prompts.SYSTEM, prompt="\n\n".join(parts), schema=schema,
            purpose=agent, on_wait=narrator.wait_hook(agent),
        )
        thought = first_sentences(reply.get("thought", ""))
        final = reply.get("final")
        if isinstance(final, dict) and final:
            await narrator.say(agent, "thought", "Reached a conclusion", thought or "Done.")
            return final

        action = reply.get("action")
        args = reply.get("args") if isinstance(reply.get("args"), dict) else {}
        assert isinstance(args, dict)
        if not isinstance(action, str) or not action or last:
            transcript.append(
                f"Step {step}: you returned neither a tool call nor a final answer."
            )
            continue

        await ensure_live(narrator.store, narrator.run_id)
        outcome = await toolbox.run(action, args)
        await narrator.say(
            agent, "tool", outcome.title,
            f"{thought} {outcome.note}".strip(),
            {"step": step, "action": action, "args": args,
             "evidence_id": outcome.evidence.id if outcome.evidence else None,
             "ok": outcome.ok},
        )
        transcript.append(
            f"Step {step}: thought: {thought}\naction: {action} {json.dumps(args)[:400]}\n"
            f"result:\n{outcome.prompt_block}"
        )
    raise AgentGaveUp(
        f"The {agent} agent used all {max_steps} of its steps without reaching a conclusion, "
        "so it stopped rather than guess."
    )
