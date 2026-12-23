"""The one LLM interface every caller uses (agents and the breaker).

Callers ask for JSON against a schema and get a dict back. Budgets and the
"waiting for the model" signal are part of the contract because a stranger can
trigger model calls on a free tier: a caller must be able to show the wait and
must be refused once its budget is spent.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from aegis.core.errors import AegisError

# Called with the number of seconds the client is about to sleep before a retry,
# and a short reason ("rate limited", "server error").
WaitHook = Callable[[float, str], Awaitable[None]]


class ModelUnavailable(AegisError):
    """No key configured, budget spent, or the provider kept failing."""

    code = "MODEL_UNAVAILABLE"
    http_status = 503


class ModelBudgetExhausted(ModelUnavailable):
    code = "MODEL_BUDGET_EXHAUSTED"


class LLM(Protocol):
    @property
    def model_name(self) -> str: ...

    async def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        purpose: str,
        on_wait: WaitHook | None = None,
    ) -> dict[str, Any]:
        """Return a JSON object matching ``schema``.

        ``purpose`` is a short label for logs and budgets ("diagnose", "break").
        Raises ``ModelUnavailable`` (or ``ModelBudgetExhausted``) instead of
        returning something made up.
        """
        ...
