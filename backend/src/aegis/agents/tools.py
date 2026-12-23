"""Read-only tools over ``TestbedAPI`` and the per-run evidence ledger.

Every successful tool call becomes a piece of evidence with an id (``ev_3``)
that a diagnosis must cite. Everything the testbed returns (logs, code, file
names, probe details) reaches a prompt only through ``wrap_untrusted``.

A tool that could not reach its source says so ("could not read") and records
no evidence: "found nothing" and "could not look" stay distinct.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from aegis.agents.ports import TestbedAPI
from aegis.contracts.testbed import Metrics, ProbeResult, Samples
from aegis.core.errors import AegisError, ExternalServiceError

MAX_RESULT_CHARS = 6000
MAX_LEDGER = 500

_BREAKOUT = re.compile(r"<\s*/?\s*untrusted", re.IGNORECASE)
_SOURCE_SAFE = re.compile(r"[^A-Za-z0-9_.:/\- ]")


def wrap_untrusted(source: str, text: str) -> str:
    """The only way testbed-originated text may enter a prompt.

    Any ``<untrusted`` / ``</untrusted`` inside the text is defused so the data
    cannot close its own wrapper and pose as instructions.
    """
    label = _SOURCE_SAFE.sub("_", source)[:120]
    body = _BREAKOUT.sub(lambda m: m.group(0).replace("<", "&lt;"), text)
    return f'<untrusted source="{label}">\n{body}\n</untrusted>'


def clip(text: str, limit: int, *, keep: str = "head") -> str:
    if len(text) <= limit:
        return text
    if keep == "tail":
        return "[... earlier output cut ...]\n" + text[-limit:]
    return text[:limit] + "\n[... output cut ...]"


@dataclass(frozen=True)
class Evidence:
    id: str
    source: str
    summary: str
    excerpt: str


@dataclass
class EvidenceLedger:
    """Evidence gathered in one attempt. ``start`` keeps ids unique across attempts."""

    start: int = 0
    _items: dict[str, Evidence] = field(default_factory=dict)

    def add(self, source: str, summary: str, excerpt: str) -> Evidence:
        if len(self._items) >= MAX_LEDGER:
            raise AegisError("The evidence ledger is full", code="LEDGER_FULL")
        ev = Evidence(
            id=f"ev_{self.start + len(self._items) + 1}",
            source=source,
            summary=summary,
            excerpt=clip(excerpt, MAX_RESULT_CHARS),
        )
        self._items[ev.id] = ev
        return ev

    def get(self, evidence_id: str) -> Evidence | None:
        return self._items.get(evidence_id)

    def __contains__(self, evidence_id: object) -> bool:
        return evidence_id in self._items

    def all(self) -> list[Evidence]:
        return list(self._items.values())


# --------------------------------------------------------------------------- #
# renderers (shared by Detect and the tool loop)                               #
# --------------------------------------------------------------------------- #


def render_probe(p: ProbeResult) -> tuple[str, str]:
    failed = p.failed_steps()
    summary = (
        "Every user journey step passed"
        if not failed
        else f"{len(failed)} of {len(p.steps)} user journey steps failed"
    )
    lines = [
        f"- {s.name}: {'ok' if s.ok else 'FAILED'} status={s.status} "
        f"latency_ms={s.latency_ms:.0f} {s.detail}".rstrip()
        for s in p.steps
    ]
    return summary, "\n".join(lines)


def render_samples(s: Samples) -> tuple[str, str]:
    total = len(s.samples)
    bad = [x for x in s.samples if not x.ok]
    counts: dict[str, int] = {}
    for x in bad:
        for step in x.failed:
            counts[step] = counts.get(step, 0) + 1
    summary = f"{len(bad)} of {total} background checks failed"
    lines = [f"failures by step: {json.dumps(counts)}"]
    lines += [
        f"at={x.at:.0f} ok={x.ok} latency_ms={x.latency_ms:.0f} failed={x.failed}"
        for x in s.samples[-20:]
    ]
    return summary, "\n".join(lines)


def render_metrics(m: Metrics) -> tuple[str, str]:
    unhealthy = unhealthy_services(m)
    summary = (
        "All containers look healthy"
        if not unhealthy
        else f"{len(unhealthy)} container(s) look unhealthy"
    )
    lines = [
        f"- {s.name}: state={s.state} health={s.health} restarts={s.restarts} "
        f"cpu_pct={s.cpu_pct} mem_mb={s.mem_mb}"
        for s in m.services
    ]
    return summary, "\n".join(lines)


def unhealthy_services(m: Metrics) -> list[str]:
    return [s.name for s in m.services if s.state != "running" or s.health == "unhealthy"]


# --------------------------------------------------------------------------- #
# the toolbox                                                                  #
# --------------------------------------------------------------------------- #

TOOL_HELP: dict[str, str] = {
    "probe": "probe {} - run the user journey now and see which steps fail",
    "samples": "samples {since?: epoch seconds} - recent background checks of the journey",
    "metrics": "metrics {} - state, health, restarts, CPU and memory of each container",
    "logs": "logs {service, tail?: <=400} - the last log lines of one service",
    "list_files": "list_files {service?} - source files of the app (or of one service)",
    "read_file": "read_file {path, start?, end?} - read up to 400 lines of a source file",
    "search": "search {pattern, service?} - literal text search across the source",
}
ALL_TOOLS: tuple[str, ...] = tuple(TOOL_HELP)
CODE_TOOLS: tuple[str, ...] = ("list_files", "read_file", "search")

ARGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "service": {"type": "string"},
        "path": {"type": "string"},
        "pattern": {"type": "string"},
        "start": {"type": "integer"},
        "end": {"type": "integer"},
        "tail": {"type": "integer"},
        "since": {"type": "number"},
    },
}


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    title: str  # plain English, for the timeline
    note: str  # one short sentence about the result
    prompt_block: str  # what the model sees (always wrapped when from the testbed)
    evidence: Evidence | None = None


class _BadArgs(ValueError):
    pass


def _str_arg(args: dict[str, Any], name: str, *, required: bool, limit: int = 300) -> str | None:
    value = args.get(name)
    if value is None or value == "":
        if required:
            raise _BadArgs(f"'{name}' is required")
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise _BadArgs(f"'{name}' must be a short string")
    return value


def _int_arg(args: dict[str, Any], name: str, default: int, lo: int, hi: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _BadArgs(f"'{name}' must be a number")
    return max(lo, min(hi, int(value)))


class Toolbox:
    def __init__(
        self, testbed: TestbedAPI, ledger: EvidenceLedger, allowed: tuple[str, ...] = ALL_TOOLS
    ) -> None:
        self._tb = testbed
        self.ledger = ledger
        self.allowed = allowed

    def help_text(self) -> str:
        return "\n".join(TOOL_HELP[name] for name in self.allowed)

    async def run(self, action: str, args: dict[str, Any]) -> ToolOutcome:
        if action not in self.allowed:
            return ToolOutcome(
                False, "Tried an unknown tool", f"There is no tool called '{action[:40]}'.",
                f"Error: unknown tool. Use one of: {', '.join(self.allowed)}.",
            )
        try:
            return await self._dispatch(action, args)
        except _BadArgs as exc:
            return ToolOutcome(
                False, f"Used {action} incorrectly",
                "The request was malformed, so it was not run.",
                f"Error: {exc}. Tool usage: {TOOL_HELP[action]}",
            )
        except ExternalServiceError as exc:
            return ToolOutcome(
                False, f"Could not run {action}",
                "That source could not be read right now, which is different from finding "
                "nothing there.",
                f"Error: the source is unavailable right now ({exc.code}). This is not the "
                "same as finding nothing.",
            )
        except (AegisError, ValueError) as exc:
            code = exc.code if isinstance(exc, AegisError) else "REJECTED"
            return ToolOutcome(
                False, f"Could not run {action}", "The testbed refused that request.",
                f"Error: the request was refused ({code}). Check the path or arguments.",
            )

    def _record(self, source: str, summary: str, text: str, title: str) -> ToolOutcome:
        ev = self.ledger.add(source, summary, text)
        block = f"[{ev.id}] {summary}\n" + wrap_untrusted(source, ev.excerpt)
        return ToolOutcome(True, title, f"{summary} (saved as {ev.id}).", block, ev)

    async def _dispatch(self, action: str, args: dict[str, Any]) -> ToolOutcome:
        if action == "probe":
            summary, text = render_probe(await self._tb.probe())
            return self._record("probe", summary, text, "Ran the user journey")
        if action == "samples":
            since = args.get("since")
            if not isinstance(since, int | float) or isinstance(since, bool):
                since = time.time() - 300
            summary, text = render_samples(await self._tb.samples(since=float(since)))
            return self._record("samples", summary, text, "Looked at recent background checks")
        if action == "metrics":
            summary, text = render_metrics(await self._tb.metrics())
            return self._record("metrics", summary, text, "Checked container health")
        if action == "logs":
            service = _str_arg(args, "service", required=True, limit=64)
            assert service is not None
            tail = _int_arg(args, "tail", 200, 1, 400)
            logs = await self._tb.logs(service, tail=tail)
            text = clip("\n".join(logs.lines), MAX_RESULT_CHARS, keep="tail")
            return self._record(
                f"logs:{service}", f"{len(logs.lines)} log lines from {service}", text,
                f"Read the logs of {service}",
            )
        if action == "list_files":
            service = _str_arg(args, "service", required=False, limit=64)
            tree = await self._tb.tree(service)
            text = "\n".join(tree.files[:400])
            where = service or "the app"
            return self._record(
                f"tree:{service or 'all'}", f"{len(tree.files)} source files in {where}", text,
                f"Listed the source files of {where}",
            )
        if action == "read_file":
            path = _str_arg(args, "path", required=True)
            assert path is not None
            start = _int_arg(args, "start", 1, 1, 1_000_000)
            end = _int_arg(args, "end", start + 399, start, start + 399)
            f = await self._tb.read_file(path, start=start, end=end)
            return self._record(
                f"file:{f.path}", f"Lines {f.start}-{f.end} of {f.total_lines} in {f.path}",
                f.text, f"Opened {f.path}",
            )
        # search
        pattern = _str_arg(args, "pattern", required=True, limit=200)
        assert pattern is not None
        if len(pattern) < 2:
            raise _BadArgs("'pattern' needs at least 2 characters")
        service = _str_arg(args, "service", required=False, limit=64)
        res = await self._tb.search(pattern, service)
        text = "\n".join(f"{m.path}:{m.line}: {m.text}" for m in res.matches) or "(no matches)"
        return self._record(
            f"search:{pattern[:40]}", f"{len(res.matches)} matches for the searched text", text,
            "Searched the code",
        )
