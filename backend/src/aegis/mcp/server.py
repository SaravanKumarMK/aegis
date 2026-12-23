"""Tiny read-only MCP server over runs and events: ``python -m aegis.mcp.server`` (stdio).

Three tools, no writes, and no access to break records (``run_reveals``).
Needs only ``AEGIS_DATABASE_URL``.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from aegis.api import views
from aegis.core.clock import SYSTEM_CLOCK
from aegis.core.config import Settings
from aegis.persistence import Repo, create_pool

server = MCPServer(name="aegis", instructions="Read-only view of Aegis runs and their events.")
_repo: Repo | None = None


async def _get_repo() -> Repo:
    global _repo
    if _repo is None:
        settings = Settings()
        settings.require("mcp")
        _repo = Repo(await create_pool(settings.database_url.get_secret_value(), max_size=2))
    return _repo


def use_repo(repo: Repo | None) -> None:
    """Tests inject a repository here."""
    global _repo
    _repo = repo


@server.tool(description="List recent runs, newest first. Optional status filter.")
async def list_runs(status: str | None = None, limit: int = 20) -> dict[str, Any]:
    repo = await _get_repo()
    rows = await repo.list_runs(status=status, limit=max(1, min(limit, 100)))
    now = SYSTEM_CLOCK.now()
    return {"runs": [views.run_summary(r, now) for r in rows]}


@server.tool(description="One run: status, stages, diagnosis, patch and verification.")
async def get_run(run_id: str) -> dict[str, Any]:
    row = await (await _get_repo()).get_run(run_id)
    if row is None:
        return {"error": "no such run"}
    marks = views.stage_marks(await (await _get_repo()).list_events(run_id, kind="stage"))
    return views.run_detail(row, SYSTEM_CLOCK.now(), app_url="", marks=marks)


@server.tool(description="The timeline events of one run, after a sequence number.")
async def run_events(run_id: str, after: int = 0) -> dict[str, Any]:
    rows = await (await _get_repo()).list_events(run_id, after=max(0, after))
    return {"events": [views.event(r) for r in rows]}


if __name__ == "__main__":
    server.run("stdio")
