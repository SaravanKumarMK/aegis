"""One testbed as a compose project: start, rebuild a service, candidates.

The base compose file lives in the live tree (``aegis/compose.yaml``). Which
services are rebuilt from live source is recorded in a generated override
*outside* that tree, because the override names the broken service.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import yaml

from aegis.testbed.catalog import CANDIDATE_PREFIX, Build, ServiceSpec, TestbedSpec, is_candidate
from aegis.testbed.docker_ops import CmdResult, ContainerInfo, Docker
from aegis.testbed.workspace import Workspace

BUILD_TIMEOUT_S = 1500.0  # cold C# and Java builds pull large SDK images
UP_TIMEOUT_S = 300.0
DOWN_TIMEOUT_S = 180.0
PULL_TIMEOUT_S = 1500.0
CANDIDATE_CPUS = 0.5
CANDIDATE_PIDS = 256


def _build_block(spec: ServiceSpec, context: Path, base_image: str | None) -> dict[str, Any]:
    block: dict[str, Any] = {"context": str(context)}
    if spec.build is Build.OVERLAY:
        if not base_image or not spec.overlay_workdir:
            raise ValueError(f"overlay build needs a base image for {spec.name}")
        block["dockerfile_inline"] = f"FROM {base_image}\nCOPY . {spec.overlay_workdir}/\n"
    return block


class Stack:
    def __init__(self, spec: TestbedSpec, ws: Workspace, docker: Docker) -> None:
        self.spec = spec
        self.ws = ws
        self.docker = docker

    # --------------------------------------------------------------- files

    @property
    def base_file(self) -> Path:
        return self.ws.live(self.spec.id) / "aegis" / "compose.yaml"

    @property
    def override_file(self) -> Path:
        return self.ws.override_root / f"{self.spec.id}.yaml"

    @property
    def _override_state(self) -> Path:
        return self.ws.override_root / f"{self.spec.id}.json"

    def base_config(self) -> dict[str, Any]:
        data: dict[str, Any] = yaml.safe_load(self.base_file.read_text(encoding="utf-8"))
        return data

    def files(self) -> list[Path]:
        return [self.base_file, *([self.override_file] if self.override_file.exists() else [])]

    def live_image(self, svc: str) -> str:
        return f"{self.spec.project}/{self.spec.id}-{svc}:live"

    # ------------------------------------------------- built-from-source set

    def overridden(self) -> set[str]:
        if not self._override_state.exists():
            return set()
        return set(json.loads(self._override_state.read_text(encoding="utf-8")))

    def built_services(self) -> list[str]:
        """Services whose image comes from live source rather than a registry."""
        base = self.base_config().get("services", {})
        names = [n for n, s in base.items() if "build" in s]
        return names + sorted(self.overridden() - set(names))

    def set_built(self, svc: str, built: bool) -> None:
        spec = self.spec.service(svc)
        if spec is None or spec.build in (Build.NONE, Build.COMPOSE):
            return
        current = self.overridden()
        current = current | {svc} if built else current - {svc}
        self._write_override(current)

    def drop_overrides(self) -> None:
        self.override_file.unlink(missing_ok=True)
        self._override_state.unlink(missing_ok=True)

    def _write_override(self, services: set[str]) -> None:
        if not services:
            self.drop_overrides()
            return
        base = self.base_config()["services"]
        out: dict[str, Any] = {"services": {}}
        for name in sorted(services):
            spec = self.spec.service(name)
            assert spec is not None and spec.build_context is not None
            ctx = self.ws.live(self.spec.id) / spec.build_context
            out["services"][name] = {
                "image": self.live_image(name),
                "build": _build_block(spec, ctx, base[name].get("image")),
            }
        self.override_file.write_text(yaml.safe_dump(out, sort_keys=True), encoding="utf-8")
        self._override_state.write_text(json.dumps(sorted(services)), encoding="utf-8")

    # ----------------------------------------------------------- commands

    async def _compose(self, args: list[str], timeout_s: float) -> CmdResult:
        return await self.docker.compose(self.spec.project, self.files(), args, timeout_s=timeout_s)

    async def pull(self) -> CmdResult:
        return await self._compose(["pull", "--ignore-buildable", "--quiet"], PULL_TIMEOUT_S)

    async def build(self, svc: str) -> CmdResult:
        return await self._compose(["build", svc], BUILD_TIMEOUT_S)

    async def up(
        self, services: list[str], *, deps: bool = False, recreate: bool = False
    ) -> CmdResult:
        args = ["up", "-d", "--no-build"]
        if not deps:
            args.append("--no-deps")
        if recreate:
            args.append("--force-recreate")
        return await self._compose(args + services, UP_TIMEOUT_S)

    async def down(self) -> CmdResult:
        return await self._compose(["down", "--remove-orphans", "-v", "-t", "5"], DOWN_TIMEOUT_S)

    async def rebuild(self, svc: str) -> CmdResult:
        """Build ``svc`` from live source and recreate its container."""
        self.set_built(svc, True)
        built = await self.build(svc)
        if not built.ok:
            return built
        return await self.up([svc], recreate=True)

    async def revert_to_release(self, svc: str) -> CmdResult:
        """Back to the registry image when the live source equals pristine."""
        spec = self.spec.service(svc)
        if (
            spec is not None
            and spec.build not in (Build.NONE, Build.COMPOSE)
            and spec.source_dir
            and self.ws.dir_matches_pristine(self.spec.id, spec.source_dir)
        ):
            self.set_built(svc, False)
            return await self.up([svc], recreate=True)
        return await self.rebuild(svc)

    async def containers(self) -> list[ContainerInfo]:
        # Patch-test copies share the project; they are never the live testbed.
        return [c for c in await self.docker.containers(self.spec.project)
                if not is_candidate(c.service)]

    async def container(self, svc: str) -> ContainerInfo | None:
        return next((c for c in await self.containers() if c.service == svc), None)

    # ---------------------------------------------------------- candidates

    def candidate_config(self, job_id: str, patched: dict[str, Path]) -> dict[str, Any]:
        """A full copy of the testbed on one ``internal`` network.

        No ports, no volumes, capped memory and CPU, no Aegis environment. The
        patched services build from scratch copies; everything else reuses the
        images the live project already runs. The copy runs inside the live
        project under ``cand-`` service names, each keeping its original name
        as a network alias so the services still find one another.
        """
        base = self.base_config()
        built = set(self.built_services())
        network = candidate_network(job_id)
        services: dict[str, Any] = {}
        for name, svc in base.get("services", {}).items():
            s = copy.deepcopy(svc)
            for key in ("ports", "volumes", "build", "container_name", "extends", "links"):
                s.pop(key, None)
            deps = s.get("depends_on")
            if isinstance(deps, list):
                s["depends_on"] = [candidate_service(d) for d in deps]
            elif isinstance(deps, dict):
                s["depends_on"] = {candidate_service(d): v for d, v in deps.items()}
            env = s.get("environment")
            if isinstance(env, dict):
                s["environment"] = {k: v for k, v in env.items() if not k.startswith("AEGIS")}
            s["networks"] = {"cand": {"aliases": [name]}}
            s["mem_limit"] = s.get("mem_limit", "256m")
            s["cpus"] = CANDIDATE_CPUS
            # Agent-written code runs here: no fork bombs, no setuid escalation.
            s["pids_limit"] = CANDIDATE_PIDS
            s["security_opt"] = sorted({*s.get("security_opt", []), "no-new-privileges:true"})
            spec = self.spec.service(name)
            if name in patched and spec is not None:
                s["image"] = self.candidate_image(job_id, name)
                block = _build_block(spec, patched[name], svc.get("image"))
                if spec.build is Build.COMPOSE:
                    original = svc.get("build") or {}
                    if isinstance(original, dict) and "target" in original:
                        block["target"] = original["target"]
                s["build"] = block
            elif name in built:
                s["image"] = self.live_image(name)
            services[candidate_service(name)] = s
        return {
            "name": self.spec.project,
            "services": services,
            "networks": {"cand": {"name": network, "internal": True}},
        }

    def candidate_image(self, job_id: str, svc: str) -> str:
        return f"{self.spec.project}/{CANDIDATE_PREFIX}{self.spec.id}-{svc}:{job_id}"

    def candidate_images(self, job_id: str, patched: dict[str, Path]) -> list[str]:
        return [self.candidate_image(job_id, n) for n in patched]


def candidate_service(name: str) -> str:
    return f"{CANDIDATE_PREFIX}{name}"


def candidate_network(job_id: str) -> str:
    return f"aegis-testbed-cand-{job_id}"


async def wait_for(predicate: Any, *, timeout_s: float, interval: float = 2.0) -> bool:
    """Poll an async predicate until true or ``timeout_s`` elapses."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        if await predicate():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(interval)
