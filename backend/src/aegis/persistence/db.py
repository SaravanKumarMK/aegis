"""Connection pool and the forward-only migrator."""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from typing import Any

import asyncpg

from aegis.core.errors import ConfigError, DatabaseResuming
from aegis.core.logging import get_logger

log = get_logger(__name__)

# Arbitrary constant; serialises migrations when the API and runner boot together.
_MIGRATION_LOCK = 0x4AE615


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def dumps(value: Any) -> str:
    return json.dumps(value, default=_json_default)


async def _init_connection(conn: Any) -> None:
    for typ in ("json", "jsonb"):
        await conn.set_type_codec(typ, encoder=dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(dsn: str, *, statement_timeout_ms: int = 15_000, max_size: int = 5) -> Any:
    """A small pool. Neon's free tier caps connections, and Cloud Run runs at
    most two API instances, so five per process is plenty."""
    try:
        return await asyncpg.create_pool(
            dsn,
            min_size=1,
            max_size=max_size,
            command_timeout=statement_timeout_ms / 1000 + 5,
            server_settings={"statement_timeout": str(statement_timeout_ms)},
            init=_init_connection,
            timeout=30,
        )
    except (OSError, asyncpg.PostgresError) as exc:
        raise DatabaseResuming(f"database unreachable: {type(exc).__name__}") from exc


def _migration_files() -> list[tuple[str, str]]:
    root = resources.files("aegis.persistence") / "migrations"
    return sorted(
        (p.name, p.read_text(encoding="utf-8")) for p in root.iterdir() if p.name.endswith(".sql")
    )


def checksum(sql: str) -> str:
    # Normalise line endings so a CRLF checkout on Windows is not "drift".
    return hashlib.sha256(sql.replace("\r\n", "\n").encode()).hexdigest()


async def migrate(pool: Any, files: list[tuple[str, str]] | None = None) -> list[str]:
    """Apply pending migrations in order; return the versions applied.

    An applied file whose checksum changed is a hard error: migrations are
    forward-only, so the fix is a new file, never an edit.
    """
    files = files if files is not None else _migration_files()
    applied_now: list[str] = []
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK)
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version text PRIMARY KEY, checksum text NOT NULL,"
                " applied_at timestamptz NOT NULL DEFAULT now())"
            )
            rows = await conn.fetch("SELECT version, checksum FROM schema_migrations")
            done = {r["version"]: r["checksum"] for r in rows}
            for version, sql in files:
                digest = checksum(sql)
                if version in done:
                    if done[version] != digest:
                        raise ConfigError(
                            f"migration {version} was edited after it was applied",
                            code="MIGRATION_DRIFT",
                        )
                    continue
                async with conn.transaction():
                    await conn.execute(sql)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES ($1, $2)",
                        version, digest,
                    )
                applied_now.append(version)
                log.info("migration applied", version=version)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK)
    return applied_now
