"""Every Docker call the agent makes, behind one small protocol.

The SDK is synchronous, so each call runs in a worker thread with a deadline;
``docker compose`` and ``docker build`` run as asyncio subprocesses that are
killed on timeout. Nothing here takes a caller-supplied command: arguments are
built by the agent from the catalog.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from aegis.core.errors import ExternalServiceError
from aegis.core.logging import get_logger
from aegis.core.resilience import with_timeout

log = get_logger(__name__)

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
_OUTPUT_CAP = 64_000


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


@dataclass(frozen=True, slots=True)
class CmdResult:
    rc: int
    output: str

    @property
    def ok(self) -> bool:
        return self.rc == 0

    def tail(self, chars: int = 3000) -> str:
        return self.output[-chars:]


@dataclass(frozen=True, slots=True)
class ContainerInfo:
    id: str
    service: str
    state: str  # running | exited | restarting | created ...
    health: str  # healthy | unhealthy | starting | none
    restarts: int
    started_at: str = ""
    ips: dict[str, str] = field(default_factory=dict)  # network name -> address


class Docker(Protocol):
    async def compose(
        self, project: str, files: Sequence[Path], args: Sequence[str], *, timeout_s: float
    ) -> CmdResult: ...

    async def cli(self, args: Sequence[str], *, timeout_s: float) -> CmdResult: ...

    async def containers(self, project: str) -> list[ContainerInfo]: ...

    async def logs(self, container_id: str, tail: int) -> str: ...

    async def stats(self, container_id: str) -> tuple[float | None, float | None]: ...

    async def exec(self, container_id: str, cmd: list[str], *, timeout_s: float) -> CmdResult: ...

    async def ensure_network(self, name: str) -> None: ...

    async def connect_self(self, network: str) -> None: ...

    async def disconnect_self(self, network: str) -> None: ...


async def run_process(
    args: Sequence[str], *, timeout_s: float, cwd: Path | None = None
) -> CmdResult:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(cwd) if cwd else None,
    )
    try:
        out = await asyncio.wait_for(_read_tail(proc), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return CmdResult(124, f"timed out after {timeout_s:.0f}s")
    text = strip_ansi(out.decode("utf-8", errors="replace"))
    return CmdResult(proc.returncode or 0, text[-_OUTPUT_CAP:])


async def _read_tail(proc: asyncio.subprocess.Process) -> bytes:
    """Drain stdout keeping only the last bytes: a build log can run to
    hundreds of MB, and only its tail is ever shown."""
    assert proc.stdout is not None
    # Twice the cap, so ANSI codes stripped later still leave a full tail.
    keep = 2 * _OUTPUT_CAP
    tail = bytearray()
    while chunk := await proc.stdout.read(65_536):
        tail += chunk
        if len(tail) > keep:
            del tail[:-keep]
    await proc.wait()
    return bytes(tail)


def _cpu_pct(s: dict[str, Any]) -> float | None:
    try:
        cpu, pre = s["cpu_stats"], s["precpu_stats"]
        delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        system = cpu["system_cpu_usage"] - pre.get("system_cpu_usage", 0)
        ncpu = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
    except (KeyError, TypeError):
        return None
    if system <= 0 or delta < 0:
        return 0.0
    return round(float(delta) / float(system) * float(ncpu) * 100.0, 2)


def _mem_mb(s: dict[str, Any]) -> float | None:
    mem = s.get("memory_stats") or {}
    usage = mem.get("usage")
    if usage is None:
        return None
    stats = mem.get("stats") or {}
    cache = stats.get("inactive_file", stats.get("cache", 0))
    return round(float(usage - cache) / (1024 * 1024), 1)


class RealDocker:
    """Docker SDK plus the CLI. The only class in Aegis that reaches the socket."""

    def __init__(self, self_container: str, *, sdk_timeout: float = 30.0) -> None:
        import docker  # the `testbed` extra; the cloud images never install it

        self._client = docker.from_env(timeout=int(sdk_timeout))
        self._self = self_container
        self._sdk_timeout = sdk_timeout

    async def _sdk(self, what: str, fn: Any, *args: Any, timeout_s: float | None = None) -> Any:
        try:
            return await with_timeout(
                asyncio.to_thread(fn, *args), timeout_s or self._sdk_timeout, what=what
            )
        except ExternalServiceError:
            raise
        except Exception as exc:  # the SDK raises its own hierarchy
            raise ExternalServiceError(f"docker {what} failed: {type(exc).__name__}") from exc

    async def compose(
        self, project: str, files: Sequence[Path], args: Sequence[str], *, timeout_s: float
    ) -> CmdResult:
        cmd = ["docker", "compose", "-p", project]
        for f in files:
            cmd += ["-f", str(f)]
        return await run_process([*cmd, *args], timeout_s=timeout_s)

    async def cli(self, args: Sequence[str], *, timeout_s: float) -> CmdResult:
        return await run_process(["docker", *args], timeout_s=timeout_s)

    async def containers(self, project: str) -> list[ContainerInfo]:
        def _list() -> list[ContainerInfo]:
            out: list[ContainerInfo] = []
            for c in self._client.containers.list(
                all=True, filters={"label": f"com.docker.compose.project={project}"}
            ):
                attrs = c.attrs
                state = attrs.get("State") or {}
                nets = (attrs.get("NetworkSettings") or {}).get("Networks") or {}
                out.append(
                    ContainerInfo(
                        id=c.id,
                        service=c.labels.get("com.docker.compose.service", c.name),
                        state=state.get("Status", c.status),
                        health=(state.get("Health") or {}).get("Status", "none"),
                        restarts=int(attrs.get("RestartCount", 0)),
                        started_at=state.get("StartedAt", ""),
                        ips={k: v.get("IPAddress", "") for k, v in nets.items()},
                    )
                )
            return out

        result: list[ContainerInfo] = await self._sdk("list containers", _list)
        return result

    async def logs(self, container_id: str, tail: int) -> str:
        def _logs() -> str:
            raw = self._client.containers.get(container_id).logs(tail=tail, stdout=True,
                                                                  stderr=True)
            return strip_ansi(raw.decode("utf-8", errors="replace"))

        text: str = await self._sdk("logs", _logs)
        return text

    async def stats(self, container_id: str) -> tuple[float | None, float | None]:
        def _stats() -> tuple[float | None, float | None]:
            s = self._client.containers.get(container_id).stats(stream=False)
            return _cpu_pct(s), _mem_mb(s)

        result: tuple[float | None, float | None] = await self._sdk("stats", _stats, timeout_s=10)
        return result

    async def exec(self, container_id: str, cmd: list[str], *, timeout_s: float) -> CmdResult:
        def _exec() -> CmdResult:
            rc, out = self._client.containers.get(container_id).exec_run(cmd, demux=False)
            return CmdResult(int(rc), (out or b"").decode("utf-8", errors="replace"))

        result: CmdResult = await self._sdk("exec", _exec, timeout_s=timeout_s)
        return result

    async def ensure_network(self, name: str) -> None:
        def _ensure() -> None:
            # The name filter matches substrings, so compare exactly.
            if not any(n.name == name for n in self._client.networks.list(names=[name])):
                self._client.networks.create(name, driver="bridge")

        await self._sdk("ensure network", _ensure)

    async def connect_self(self, network: str) -> None:
        await self._sdk(
            "connect", lambda: self._client.networks.get(network).connect(self._self)
        )

    async def disconnect_self(self, network: str) -> None:
        await self._sdk(
            "disconnect",
            lambda: self._client.networks.get(network).disconnect(self._self, force=True),
        )
