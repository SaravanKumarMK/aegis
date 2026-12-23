"""What the agents are allowed to depend on.

The agents see the world through exactly two narrow ports. ``TestbedAPI`` is
implemented by ``aegis.clients.testbed.TestbedClient`` (signed HTTP to the
testbed agent); ``RunStore`` by ``aegis.persistence.runstore.PgRunStore``.

Deliberately absent: anything that can read the break record (``reveal``),
the database at large, the filesystem or a shell. The isolation tests assert
that ``aegis.agents`` imports none of those.
"""

from __future__ import annotations

from typing import Any, Protocol

from aegis.contracts.testbed import (
    AgentState,
    Edit,
    Logs,
    Metrics,
    PatchApplyResult,
    PatchTestResult,
    ProbeResult,
    RollbackResult,
    Samples,
    SearchResult,
    SourceFile,
    SourceTree,
)


class TestbedAPI(Protocol):
    async def state(self) -> AgentState: ...
    async def probe(self) -> ProbeResult: ...
    async def samples(self, since: float = 0.0) -> Samples: ...
    async def logs(self, service: str, tail: int = 200) -> Logs: ...
    async def metrics(self) -> Metrics: ...
    async def tree(self, service: str | None = None) -> SourceTree: ...
    async def read_file(self, path: str, start: int = 1, end: int = 400) -> SourceFile: ...
    async def search(self, pattern: str, service: str | None = None) -> SearchResult: ...

    # Long operations: each starts an agent job and waits for it, bounded.
    async def break_app(self, run_id: str, allow_llm: bool) -> dict[str, Any]: ...
    async def patch_test(self, run_id: str, edits: list[Edit]) -> PatchTestResult: ...
    async def patch_apply(self, run_id: str, edits: list[Edit]) -> PatchApplyResult: ...
    async def rollback(self, run_id: str) -> RollbackResult: ...
    async def close_run(self, run_id: str) -> None: ...


class RunStore(Protocol):
    async def get_run(self, run_id: str) -> dict[str, Any]: ...

    async def set_status(self, run_id: str, status: str, **fields: Any) -> None:
        """Update status and any of: stage timestamps (``detected_at`` ...),
        ``diagnosis``, ``patch``, ``test_result``, ``verification``, ``outcome``,
        ``error``, ``attempt``, ``learnings``. Guarded: illegal transitions raise."""
        ...

    async def add_event(
        self,
        run_id: str,
        *,
        agent: str,
        kind: str,
        title: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        """Append a timeline event; returns its sequence number."""
        ...

    async def count_model_call(self, run_id: str) -> int:
        """Increment and return the run's model-call count and the day's
        global count. Raises ``ModelBudgetExhausted`` when either cap is hit."""
        ...

    async def add_samples(self, run_id: str, samples: Samples) -> None: ...
