"""The one place that branches on ``AEGIS_RUNTIME``."""

from __future__ import annotations

from typing import Any

import httpx

from aegis.adapters.gcp.auth import MetadataTokenProvider
from aegis.adapters.gcp.secrets import GcpSecrets
from aegis.adapters.gcp.tasks import GcpTasksDispatcher
from aegis.adapters.local.dispatcher import LocalDispatcher
from aegis.adapters.local.secrets import LocalSecrets
from aegis.core.config import Runtime, Settings
from aegis.persistence.repo import Repo
from aegis.ports import JobDispatcher, SecretsProvider


async def load_settings() -> Settings:
    """Environment first, then the runtime's secrets merged over it."""
    base = Settings()
    provider: SecretsProvider
    client: httpx.AsyncClient | None = None
    if base.runtime is Runtime.GCP and base.secret_name:
        client = httpx.AsyncClient()
        provider = GcpSecrets(
            project=base.gcp_project, secret_name=base.secret_name,
            tokens=MetadataTokenProvider(client), client=client,
        )
    else:
        provider = LocalSecrets()
    try:
        secrets = await provider.load()
    finally:
        if client is not None:
            await client.aclose()
    # Init kwargs outrank the environment in pydantic-settings, so the bundle wins.
    overrides: dict[str, Any] = dict(secrets)
    return Settings(**overrides) if overrides else base


def make_dispatcher(settings: Settings, repo: Repo) -> JobDispatcher:
    if settings.runtime is Runtime.GCP:
        client = httpx.AsyncClient()
        return GcpTasksDispatcher(
            repo,
            project=settings.gcp_project, region=settings.gcp_region,
            queue=settings.tasks_queue, runner_job=settings.runner_job,
            service_account=settings.tasks_service_account,
            tokens=MetadataTokenProvider(client), client=client,
        )
    return LocalDispatcher(repo, settings.runner_url, settings.keyring())


__all__ = ["load_settings", "make_dispatcher"]
