"""``PgRunStore``: the agents' only window onto the database (agents.ports.RunStore)."""

from __future__ import annotations

from typing import Any

from aegis.contracts.testbed import Samples
from aegis.core.clock import SYSTEM_CLOCK, Clock
from aegis.core.errors import NotFoundError
from aegis.persistence.repo import Repo


class PgRunStore:
    def __init__(
        self, repo: Repo, *, run_budget: int, daily_cap: int, clock: Clock = SYSTEM_CLOCK
    ) -> None:
        self._repo = repo
        self._run_budget = run_budget
        self._daily_cap = daily_cap
        self._clock = clock

    async def get_run(self, run_id: str) -> dict[str, Any]:
        run = await self._repo.get_run(run_id)
        if run is None:
            raise NotFoundError("no such run", context={"run_id": run_id})
        return run

    async def set_status(self, run_id: str, status: str, **fields: Any) -> None:
        await self._repo.transition(run_id, status, self._clock.now(), **fields)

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
        return await self._repo.add_event(
            run_id, agent=agent, kind=kind, title=title, message=message, detail=detail
        )

    async def count_model_call(self, run_id: str) -> int:
        return await self._repo.count_model_call(
            run_id, run_budget=self._run_budget, daily_cap=self._daily_cap,
            day=self._clock.now().date(),
        )

    async def add_samples(self, run_id: str, samples: Samples) -> None:
        await self._repo.add_samples(run_id, [s.model_dump() for s in samples.samples])
