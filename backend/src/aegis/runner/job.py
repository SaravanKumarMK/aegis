"""Cloud Run Job entry point: ``python -m aegis.runner.job``.

Reads ``AEGIS_JOB_ID``, claims that row and runs it. Exit 0 when the job ran
(or was already claimed by an earlier delivery), non-zero when it failed.

On a Cloud Run retry (``CLOUD_RUN_TASK_ATTEMPT`` > 0) a row still ``running``
was claimed by the attempt that died; it is failed with its run, not re-run,
because jobs mutate the testbed.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from datetime import UTC, datetime

from aegis.adapters import load_settings
from aegis.core.errors import AegisError
from aegis.core.logging import configure_logging, get_logger
from aegis.runner.execute import build_context, run_claimed

log = get_logger(__name__)


def task_attempt() -> int:
    try:
        return int(os.environ.get("CLOUD_RUN_TASK_ATTEMPT", "0") or 0)
    except ValueError:
        return 0


def _cancel_on_sigterm() -> None:
    """Cloud Run sends SIGTERM before killing the task; turn it into a
    cancellation so ``run_claimed`` records the job and its run first."""
    task = asyncio.current_task()
    if task is None:
        return
    with contextlib.suppress(NotImplementedError, RuntimeError):  # Windows has no handler
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)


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
    _cancel_on_sigterm()
    ctx = await build_context(settings)
    try:
        if task_attempt() > 0 and await ctx.repo.fail_running_job(job_id, datetime.now(UTC)):
            log.error("an earlier attempt died mid-job; failed it instead of re-running",
                      job_id=job_id)
            return 1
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
