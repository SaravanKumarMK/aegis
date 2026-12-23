"""Reads the break record. Used by the API's report endpoint only.

Kept out of ``TestbedClient`` so nothing holding the agents' port can reach it.
The caller must check the run is terminal first; the agent also refuses until
the run is closed.
"""

from __future__ import annotations

import httpx

from aegis.clients.testbed import SignedHttp
from aegis.contracts.testbed import Reveal
from aegis.core.signing import Keyring


class RevealClient:
    def __init__(
        self, base_url: str, keyring: Keyring, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._http = SignedHttp(base_url, keyring, transport=transport, timeout_s=15.0)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def reveal(self, run_id: str) -> Reveal:
        """Close the run at the agent (idempotent), then read its break record."""
        await self._http.post_json(f"/v1/runs/{run_id}/close")
        return Reveal.model_validate(await self._http.get_json(f"/v1/runs/{run_id}/reveal"))
