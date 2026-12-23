"""Access tokens from the Cloud Run metadata server, cached until near expiry."""

from __future__ import annotations

import asyncio
import time

import httpx

from aegis.core.errors import AuthenticationError, ExternalServiceError
from aegis.core.resilience import retry_async

# A URL, not a secret.
TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"  # noqa: S105
)


class MetadataTokenProvider:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._token: tuple[str, float] | None = None
        self._lock = asyncio.Lock()

    async def token(self) -> str:
        async with self._lock:
            if self._token and time.monotonic() < self._token[1]:
                return self._token[0]

            async def fetch() -> tuple[str, float]:
                try:
                    resp = await self._client.get(
                        TOKEN_URL, headers={"Metadata-Flavor": "Google"}, timeout=5.0
                    )
                except httpx.TransportError as exc:
                    raise ExternalServiceError(f"metadata server: {type(exc).__name__}") from exc
                if resp.status_code >= 500:
                    raise ExternalServiceError(f"metadata server answered {resp.status_code}")
                if resp.status_code != 200:
                    raise AuthenticationError(f"metadata server answered {resp.status_code}")
                data = resp.json()
                ttl = max(0.0, float(data.get("expires_in", 0)) - 60.0)
                return str(data["access_token"]), time.monotonic() + ttl

            self._token = await retry_async(fetch, attempts=3, what="metadata token")
            return self._token[0]
