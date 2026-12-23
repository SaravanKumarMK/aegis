"""Per-run model-call budget.

Every model call a run makes goes through this wrapper, which asks the store to
count it first. The store raises ``ModelBudgetExhausted`` once the run's or the
day's cap is reached, so the call is never made. Agents never see the counter
and so cannot raise their own budget.
"""

from __future__ import annotations

from typing import Any, Protocol

from aegis.llm.base import LLM, WaitHook
from aegis.llm.gemini import REQUEST_HOOK


class CallCounter(Protocol):
    async def count_model_call(self, run_id: str) -> int: ...


class BudgetedLLM:
    def __init__(self, inner: LLM, counter: CallCounter, run_id: str) -> None:
        self._inner = inner
        self._counter = counter
        self._run_id = run_id

    @property
    def model_name(self) -> str:
        return self._inner.model_name

    async def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        purpose: str,
        on_wait: WaitHook | None = None,
    ) -> dict[str, Any]:
        async def _count() -> None:
            await self._counter.count_model_call(self._run_id)

        # Count once up front so a client without the hook is still capped, and
        # then once per extra HTTP request through the hook.
        await _count()
        first = True

        async def _per_request() -> None:
            nonlocal first
            if first:
                first = False
                return
            await _count()

        token = REQUEST_HOOK.set(_per_request)
        try:
            return await self._inner.generate_json(
                system=system, prompt=prompt, schema=schema, purpose=purpose, on_wait=on_wait
            )
        finally:
            REQUEST_HOOK.reset(token)
