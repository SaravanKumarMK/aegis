from __future__ import annotations

import pytest

from aegis.core.config import Runtime, Settings
from aegis.core.errors import ConfigError

KEYS = "k1:" + "s" * 40


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("AEGIS_") or name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            monkeypatch.delenv(name)


def test_defaults_match_the_documented_values() -> None:
    s = Settings()
    assert s.runtime is Runtime.LOCAL
    assert (s.session_idle_s, s.daily_demo_cap, s.daily_model_call_cap,
            s.run_model_call_budget, s.max_fix_attempts) == (900, 20, 400, 60, 3)
    assert s.gemini_model == "gemini-3.5-flash-lite"
    assert s.gemini_fallback_model == "gemini-4-hydrogen"
    assert s.gcp_region == "us-central1"
    assert not s.llm_configured


def test_require_fails_closed_and_names_only_the_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AEGIS_DATABASE_URL", "postgresql://u:hunter2@db/x")
    with pytest.raises(ConfigError) as info:
        Settings().require("api")
    msg = str(info.value)
    assert "AEGIS_SIGNING_KEYS" in msg and "AEGIS_TESTBED_AGENT_URL" in msg
    assert "AEGIS_RUNNER_URL" in msg and "hunter2" not in msg


def test_gcp_api_needs_the_queue_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {"AEGIS_RUNTIME": "gcp", "AEGIS_DATABASE_URL": "postgresql://x",
                 "AEGIS_SIGNING_KEYS": KEYS, "AEGIS_TESTBED_AGENT_URL": "https://a"}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ConfigError) as info:
        Settings().require("api")
    assert info.value.context["missing"] == ["AEGIS_GCP_PROJECT", "AEGIS_TASKS_QUEUE",
                                             "AEGIS_RUNNER_JOB", "AEGIS_TASKS_SERVICE_ACCOUNT",
                                             "AEGIS_TRUSTED_PROXY_HOPS (>= 1 behind Cloud Run)"]
    Settings().require("runner")  # the job itself needs none of them


def test_short_signing_keys_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {"AEGIS_DATABASE_URL": "postgresql://x", "AEGIS_SIGNING_KEYS": "k1:short",
                 "AEGIS_TESTBED_AGENT_URL": "http://a"}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ConfigError):
        Settings().require("runner")


def test_google_api_key_is_accepted_as_the_gemini_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza-test")
    s = Settings()
    assert s.llm_configured and s.gemini_api_key.get_secret_value() == "AIza-test"
    assert "AIza-test" not in repr(s)


def test_mcp_needs_only_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_DATABASE_URL", "postgresql://x")
    Settings().require("mcp")
