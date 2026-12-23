"""Scripted LLM for tests only.

Nothing in runtime configuration imports this module (``factory.build_llm``
returns only the real client or ``None``), and the isolation tests assert it.
There are no scripted answers in the live demo.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aegis.llm.base import WaitHook

# A scripted reply: a JSON object, an exception to raise, or a function of the
# prompt that returns one of those.
Reply = dict[str, Any] | BaseException | Callable[[str], "dict[str, Any] | BaseException"]


@dataclass(frozen=True)
class RecordedCall:
    system: str
    prompt: str
    schema: dict[str, Any]
    purpose: str


class ScriptedLLM:
    """Replies are queued per ``purpose``; an empty queue fails the test loudly."""

    def __init__(self, script: dict[str, list[Reply]], *, model: str = "fake-model") -> None:
        self._queues: dict[str, deque[Reply]] = {k: deque(v) for k, v in script.items()}
        self._model = model
        self.calls: list[RecordedCall] = []

    @property
    def model_name(self) -> str:
        return self._model

    def remaining(self, purpose: str) -> int:
        return len(self._queues.get(purpose, ()))

    async def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        purpose: str,
        on_wait: WaitHook | None = None,  # noqa: ARG002 - part of the protocol
    ) -> dict[str, Any]:
        self.calls.append(RecordedCall(system, prompt, schema, purpose))
        queue = self._queues.get(purpose)
        if not queue:
            raise AssertionError(f"ScriptedLLM has no reply left for purpose {purpose!r}")
        reply = queue.popleft()
        if callable(reply) and not isinstance(reply, BaseException):
            reply = reply(prompt)
        if isinstance(reply, BaseException):
            raise reply
        return dict(reply)
