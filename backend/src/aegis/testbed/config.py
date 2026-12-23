"""Testbed agent settings, read once from the environment.

Every root is configurable so unit tests run against temporary directories
and never touch ``/work`` or ``/vault``.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


@dataclass(frozen=True, slots=True)
class AgentSettings:
    sources_root: Path  # pristine testbed sources baked into the image
    work_root: Path  # pristine/, live/, scratch/, snapshots/, overrides/
    vault_root: Path
    edge_network: str = "aegis-edge"
    agent_container: str = ""  # this container, for attaching to candidate networks
    probe_interval_s: float = 5.0
    app_url: str = "http://tb-app:8080/app"
    results_url: str = "http://tb-results:8080"

    @classmethod
    def from_env(cls) -> AgentSettings:
        return cls(
            sources_root=Path(_env("AEGIS_TESTBED_SOURCES", "/opt/aegis/testbeds")),
            work_root=Path(_env("AEGIS_WORK_ROOT", "/work")),
            vault_root=Path(_env("AEGIS_VAULT_ROOT", "/vault")),
            edge_network=_env("AEGIS_EDGE_NETWORK", "aegis-edge"),
            # Inside a container the hostname is the short container id.
            agent_container=_env("AEGIS_AGENT_CONTAINER", socket.gethostname()),
            probe_interval_s=float(_env("AEGIS_PROBE_INTERVAL_S", "5")),
            app_url=_env("AEGIS_TB_APP_URL", "http://tb-app:8080/app"),
            results_url=_env("AEGIS_TB_RESULTS_URL", "http://tb-results:8080"),
        )
