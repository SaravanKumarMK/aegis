"""Entrypoint: ``python -m aegis.testbed`` (uvicorn on 0.0.0.0:8002).

Fails closed: without a valid ``AEGIS_SIGNING_KEYS`` keyring the process exits
before it opens a port.
"""

from __future__ import annotations

import os

import uvicorn

from aegis.core.signing import Keyring, Verifier
from aegis.llm.base import LLM
from aegis.llm.gemini import GeminiLLM
from aegis.testbed.app import create_app
from aegis.testbed.config import AgentSettings
from aegis.testbed.docker_ops import RealDocker
from aegis.testbed.service import TestbedAgent

BREAK_MODEL = "gemini-3.5-flash-lite"


def breaker_llm() -> LLM | None:
    """At most one HTTP request per break: no retries, no fallback model."""
    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        return None
    model = os.environ.get("AEGIS_GEMINI_MODEL", "").strip() or BREAK_MODEL
    return GeminiLLM(api_key=key, model=model, fallback_model=None, max_retries=0,
                     max_requests=1)


def main() -> None:
    keyring = Keyring.parse(os.environ.get("AEGIS_SIGNING_KEYS", ""))  # ConfigError if unset
    settings = AgentSettings.from_env()
    agent = TestbedAgent(settings, RealDocker(settings.agent_container), llm=breaker_llm())
    port = int(os.environ.get("AEGIS_TESTBED_PORT", "8002"))
    uvicorn.run(create_app(agent, Verifier(keyring)), host="0.0.0.0", port=port,  # noqa: S104
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
