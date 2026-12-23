"""Secret Manager: one bundled JSON secret holding every secret setting."""

from __future__ import annotations

import base64
import json

import httpx

from aegis.adapters.gcp.tasks import TokenSource
from aegis.core.errors import AuthenticationError, ConfigError, ExternalServiceError
from aegis.core.resilience import retry_async


class GcpSecrets:
    def __init__(
        self, *, project: str, secret_name: str, tokens: TokenSource, client: httpx.AsyncClient
    ) -> None:
        self._url = (
            f"https://secretmanager.googleapis.com/v1/projects/{project}"
            f"/secrets/{secret_name}/versions/latest:access"
        )
        self._tokens = tokens
        self._client = client

    async def load(self) -> dict[str, str]:
        async def fetch() -> httpx.Response:
            token = await self._tokens.token()
            try:
                resp = await self._client.get(
                    self._url, headers={"Authorization": f"Bearer {token}"}, timeout=10.0
                )
            except httpx.TransportError as exc:
                raise ExternalServiceError(f"secret manager: {type(exc).__name__}") from exc
            if resp.status_code >= 500 or resp.status_code == 429:
                raise ExternalServiceError(f"secret manager answered {resp.status_code}")
            if resp.status_code in (401, 403):
                raise AuthenticationError(f"secret manager refused: {resp.status_code}")
            if resp.status_code != 200:
                raise ConfigError(f"secret manager answered {resp.status_code}")
            return resp

        resp = await retry_async(fetch, attempts=3, base_delay=0.5, what="secret manager")
        try:
            raw = base64.b64decode(resp.json()["payload"]["data"])
            data = json.loads(raw)
        except (KeyError, ValueError, TypeError) as exc:
            raise ConfigError("the secret bundle is not base64 JSON") from exc
        if not isinstance(data, dict):
            raise ConfigError("the secret bundle must be a JSON object")
        return {str(k): str(v) for k, v in data.items()}
