"""Settings for the API, the runner and the MCP server.

One ``Settings`` object, read from the environment (and, in GCP, from one
bundled Secret Manager secret merged over it). ``require()`` fails closed: a
process refuses to boot when a value its runtime needs is missing, and the
error names the variables, never their values.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from aegis.core.errors import ConfigError
from aegis.core.signing import Keyring


class Runtime(StrEnum):
    LOCAL = "local"
    GCP = "gcp"


class Settings(BaseSettings):
    # extra="ignore": the owner's .env carries variables for other services.
    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    runtime: Runtime = Field(Runtime.LOCAL, alias="AEGIS_RUNTIME")
    version: str = Field("3.0.0", alias="AEGIS_VERSION")
    database_url: SecretStr = Field(SecretStr(""), alias="AEGIS_DATABASE_URL")
    signing_keys: SecretStr = Field(SecretStr(""), alias="AEGIS_SIGNING_KEYS")
    testbed_agent_url: str = Field("", alias="AEGIS_TESTBED_AGENT_URL")
    runner_url: str = Field("", alias="AEGIS_RUNNER_URL")
    public_testbed_url: str = Field("http://localhost:8090", alias="AEGIS_PUBLIC_TESTBED_URL")
    allowed_origins: str = Field("http://localhost:3300", alias="AEGIS_ALLOWED_ORIGINS")
    # Proxies that append to X-Forwarded-For in front of the API. 0 locally (the
    # Next.js dev rewrite is on the same host); set it for the cloud chain.
    trusted_proxy_hops: int = Field(0, ge=0, le=5, alias="AEGIS_TRUSTED_PROXY_HOPS")

    session_idle_s: int = Field(900, ge=60, alias="AEGIS_SESSION_IDLE_S")
    daily_demo_cap: int = Field(20, ge=0, alias="AEGIS_DAILY_DEMO_CAP")
    daily_model_call_cap: int = Field(400, ge=0, alias="AEGIS_DAILY_MODEL_CALL_CAP")
    run_model_call_budget: int = Field(60, ge=0, alias="AEGIS_RUN_MODEL_CALL_BUDGET")
    max_fix_attempts: int = Field(3, ge=1, le=10, alias="AEGIS_MAX_FIX_ATTEMPTS")
    db_statement_timeout_ms: int = Field(15_000, ge=1000, alias="AEGIS_DB_STATEMENT_TIMEOUT_MS")

    gemini_api_key: SecretStr = Field(
        SecretStr(""), validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    gemini_model: str = Field("gemini-3.5-flash-lite", alias="AEGIS_GEMINI_MODEL")
    gemini_fallback_model: str = Field("gemini-4-hydrogen", alias="AEGIS_GEMINI_FALLBACK_MODEL")

    gcp_project: str = Field("", alias="AEGIS_GCP_PROJECT")
    gcp_region: str = Field("us-central1", alias="AEGIS_GCP_REGION")
    tasks_queue: str = Field("", alias="AEGIS_TASKS_QUEUE")
    runner_job: str = Field("", alias="AEGIS_RUNNER_JOB")
    tasks_service_account: str = Field("", alias="AEGIS_TASKS_SERVICE_ACCOUNT")
    secret_name: str = Field("", alias="AEGIS_SECRET_NAME")

    log_level: str = Field("INFO", alias="LOG_LEVEL")

    @property
    def llm_configured(self) -> bool:
        return bool(self.gemini_api_key.get_secret_value().strip())

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    def keyring(self) -> Keyring:
        return Keyring.parse(self.signing_keys.get_secret_value())

    def require(self, role: str) -> None:
        """Fail closed. ``role`` is ``api``, ``runner`` or ``mcp``."""
        missing: list[str] = []
        if not self.database_url.get_secret_value().strip():
            missing.append("AEGIS_DATABASE_URL")
        if role != "mcp":
            if not self.signing_keys.get_secret_value().strip():
                missing.append("AEGIS_SIGNING_KEYS")
            if not self.testbed_agent_url.strip():
                missing.append("AEGIS_TESTBED_AGENT_URL")
            if self.runtime is Runtime.LOCAL and role == "api" and not self.runner_url.strip():
                missing.append("AEGIS_RUNNER_URL")
            if self.runtime is Runtime.GCP and role == "api":
                for name, value in (
                    ("AEGIS_GCP_PROJECT", self.gcp_project),
                    ("AEGIS_TASKS_QUEUE", self.tasks_queue),
                    ("AEGIS_RUNNER_JOB", self.runner_job),
                    ("AEGIS_TASKS_SERVICE_ACCOUNT", self.tasks_service_account),
                ):
                    if not value.strip():
                        missing.append(name)
                # Behind Vercel and Cloud Run every request arrives from a proxy;
                # with 0 hops all visitors would share one rate-limit bucket.
                if self.trusted_proxy_hops < 1:
                    missing.append("AEGIS_TRUSTED_PROXY_HOPS (>= 1 behind Cloud Run)")
        if missing:
            raise ConfigError(
                "missing required settings: " + ", ".join(missing), context={"missing": missing}
            )
        if role != "mcp":
            self.keyring()  # validates format and key length


__all__ = ["Runtime", "Settings"]
