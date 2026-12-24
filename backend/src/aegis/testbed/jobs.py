"""Bounded in-memory table of long-running agent jobs."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from ulid import ULID

from aegis.contracts.testbed import AgentJob, JobStatus
from aegis.core.errors import AegisError, NotFoundError, RateLimited
from aegis.core.logging import get_logger

log = get_logger(__name__)

JobFn = Callable[[], Awaitable[dict[str, Any] | None]]


class JobTable:
    def __init__(self, capacity: int = 200) -> None:
        self._capacity = capacity
        self._jobs: OrderedDict[str, AgentJob] = OrderedDict()
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def __len__(self) -> int:
        return len(self._jobs)

    def _evict(self) -> None:
        while len(self._jobs) >= self._capacity:
            done = next((k for k, j in self._jobs.items() if j.status is not JobStatus.RUNNING),
                        None)
            if done is None:
                raise RateLimited("too many jobs are running")
            del self._jobs[done]

    def submit(self, kind: str, fn: JobFn, *, redact: bool = False) -> str:
        """Start ``fn`` in the background. ``redact`` hides error detail, for
        jobs whose exceptions could carry a file path (the breaker)."""
        self._evict()
        job_id = str(ULID()).lower()
        self._jobs[job_id] = AgentJob(job_id=job_id, kind=kind, status=JobStatus.RUNNING)
        self._tasks[job_id] = asyncio.create_task(self._run(job_id, fn, redact), name=kind)
        return job_id

    async def _run(self, job_id: str, fn: JobFn, redact: bool) -> None:
        job = self._jobs[job_id]
        try:
            result = await fn()
            self._jobs[job_id] = job.model_copy(update={"status": JobStatus.DONE,
                                                        "result": result})
        except Exception as exc:
            if isinstance(exc, AegisError):
                message = exc.message
            elif redact:
                message = "internal error"
            else:
                message = f"{type(exc).__name__}: {exc}"
            # A break job logs the type only: its message can carry a file path, and a
            # breaker path is the answer. Other jobs log the message for diagnosis.
            log.error("job failed", job_id=job_id, kind=job.kind, error=type(exc).__name__,
                      detail=None if redact else message[:300])
            self._jobs[job_id] = job.model_copy(update={"status": JobStatus.FAILED,
                                                        "error": message[:2000]})
        finally:
            self._tasks.pop(job_id, None)

    def get(self, job_id: str) -> AgentJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise NotFoundError("no such job")
        return job

    async def cancel_all(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
