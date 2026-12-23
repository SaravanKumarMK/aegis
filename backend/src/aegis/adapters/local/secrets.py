"""Local secrets: the environment, optionally overlaid by a JSON file
(``AEGIS_SECRETS_FILE``) shaped like the GCP bundle."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from aegis.core.errors import ConfigError

SECRET_NAMES = ("AEGIS_SIGNING_KEYS", "AEGIS_DATABASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY")


class LocalSecrets:
    def __init__(self, path: str | None = None) -> None:
        self._path = path if path is not None else os.environ.get("AEGIS_SECRETS_FILE", "")

    async def load(self) -> dict[str, str]:
        found = {k: os.environ[k] for k in SECRET_NAMES if os.environ.get(k)}
        if self._path:
            try:
                text = await asyncio.to_thread(Path(self._path).read_text, encoding="utf-8")
                data = json.loads(text)
            except (OSError, ValueError) as exc:
                raise ConfigError(f"cannot read secrets file: {type(exc).__name__}") from exc
            if not isinstance(data, dict):
                raise ConfigError("secrets file must be a JSON object")
            found.update({str(k): str(v) for k, v in data.items()})
        return found
