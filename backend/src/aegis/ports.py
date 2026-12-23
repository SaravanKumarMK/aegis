"""Ports the control plane depends on; ``aegis.adapters`` implements them per runtime."""

from __future__ import annotations

from typing import Any, Protocol


class JobDispatcher(Protocol):
    async def dispatch(self, kind: str, payload: dict[str, Any]) -> str:
        """Record a ``jobs`` row and start it; return the job id."""
        ...


class SecretsProvider(Protocol):
    async def load(self) -> dict[str, str]:
        """Return secret settings keyed by env name (``AEGIS_SIGNING_KEYS`` ...)."""
        ...


__all__ = ["JobDispatcher", "SecretsProvider"]
