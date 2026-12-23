"""Cloud Run Job entry point: ``python -m aegis.runner.job``.

Reads ``AEGIS_JOB_ID``, claims that row and runs it. Exit 0 when the job ran
(or was already claimed by an earlier delivery), non-zero when it failed.
"""

from __future__ import annotations

import asyncio
import os
import sys

from aegis.adapters import load_settings
from aegis.core.errors import AegisError
from aegis.core.logging import configure_logging, get_logger
from aegis.runner.execute import build_context, run_claimed

log = get_logger(__name__)


async def main() -> int:
    job_id = os.environ.get("AEGIS_JOB_ID", "").strip()
    if not job_id:
        log.error("AEGIS_JOB_ID is not set")
        return 2
    try:
        settings = await load_settings()
        settings.require("runner")
    except AegisError as exc:
        log.error("bad configuration", error=exc.message)
        return 2
    configure_logging(settings.log_level)
    ctx = await build_context(settings)
    try:
        job = await ctx.repo.claim_job(job_id)
        if job is None:
            # Cloud Tasks delivers at least once; a second delivery finds it taken.
            log.info("job is not queued; nothing to do", job_id=job_id)
            return 0
        return 0 if await run_claimed(job, ctx) else 1
    finally:
        await ctx.aclose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
