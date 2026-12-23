"""Row -> public JSON shapes (docs/rebuild/API.md). Pure functions."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from statistics import fmean
from typing import Any

from aegis.domain import STAGES, TERMINAL, RunStatus, stage_for, strip_for_run

_HEADLINES = {
    "breaking": "Breaking the app at random",
    "broken": "The app is broken",
    "detecting": "Finding what fails",
    "investigating": "Reading logs and code",
    "diagnosing": "Working out the root cause",
    "fixing": "Writing a fix",
    "testing": "Testing the fix in isolation",
    "awaiting_approval": "A fix is ready for your approval",
    "applying": "Applying the approved fix",
    "verifying": "Checking the app works again",
    "fixed": "Fixed and verified",
    "failed": "The agents could not fix it",
    "rejected": "The fix was rejected",
    "cancelled": "The run was cancelled",
}


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def epoch(value: datetime | None) -> float | None:
    return value.timestamp() if value is not None else None


def _parse(at: str | datetime) -> datetime:
    return at if isinstance(at, datetime) else datetime.fromisoformat(at)


_KNOWN = {name for name, _, _ in STAGES}
_ALIASES = {"breaker": "break"}


def is_terminal(status: str) -> bool:
    return RunStatus(status) in TERMINAL


def run_summary(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    end = row.get("ended_at") or now
    return {
        "id": row["id"],
        "testbed_id": row["testbed_id"],
        "status": row["status"],
        "strip": strip_for_run(row["status"]).value,
        "attempt": row.get("attempt", 1),
        "outcome": row.get("outcome"),
        "created_at": iso(row["created_at"]),
        "ended_at": iso(row.get("ended_at")),
        "duration_s": round((end - row["created_at"]).total_seconds(), 1),
        "model_calls": row.get("model_calls", 0),
        "headline": row.get("headline") or _HEADLINES[row["status"]],
    }


def stage_starts(marks: list[dict[str, Any]], history: list[dict[str, Any]]
                 ) -> list[tuple[str, datetime]]:
    """When each stage began. The orchestrator's ``kind="stage"`` events are the
    source (a later attempt re-runs detect inside ``investigating``); the wait
    for a human comes from status history. Before any stage event exists, the
    status history stands in."""
    starts = [(_ALIASES.get(str(m["stage"]), str(m["stage"])), _parse(m["at"]))
              for m in marks if m.get("stage")]
    if not starts:
        starts = [(name, _parse(h["at"])) for h in history
                  if (name := stage_for(h["status"])) and name != "approve"]
    starts += [("approve", _parse(h["at"])) for h in history
               if h["status"] == "awaiting_approval"]
    return sorted((s for s in starts if s[0] in _KNOWN), key=lambda s: s[1])


def stage_spans(marks: list[dict[str, Any]], history: list[dict[str, Any]],
                ended: datetime | None, now: datetime) -> dict[str, dict[str, Any]]:
    """Per stage: first start, last end, total seconds (attempts add up). A
    stage ends where the next one starts, or when the run ended."""
    starts = stage_starts(marks, history)
    spans: dict[str, dict[str, Any]] = {}
    for i, (name, start) in enumerate(starts):
        stop: datetime | None = starts[i + 1][1] if i + 1 < len(starts) else ended
        dur = ((stop or now) - start).total_seconds()
        span = spans.setdefault(name, {"started_at": start, "ended_at": None, "duration_s": 0.0})
        span["ended_at"] = stop
        span["duration_s"] += dur
    return spans


def stages(row: dict[str, Any], marks: list[dict[str, Any]], now: datetime
           ) -> list[dict[str, Any]]:
    spans = stage_spans(marks, row.get("status_history") or [], row.get("ended_at"), now)
    return [
        {"name": name, "label": label, "started_at": iso(spans[name]["started_at"]),
         "ended_at": iso(spans[name]["ended_at"]),
         "duration_s": round(spans[name]["duration_s"], 1)}
        for name, label, _ in STAGES if name in spans
    ]


def stage_marks(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"stage": (e.get("detail") or {}).get("stage"), "at": e["at"]} for e in events]


def run_detail(row: dict[str, Any], now: datetime, app_url: str,
               marks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    patch = row.get("patch")
    if isinstance(patch, dict):
        # ``edits`` is what the apply job replays; visitors read the diff instead.
        patch = {k: v for k, v in patch.items() if k != "edits"}
    return {
        **run_summary(row, now),
        "stages": stages(row, marks or [], now),
        "diagnosis": row.get("diagnosis"),
        "patch": patch,
        "test_result": row.get("test_result"),
        "verification": row.get("verification"),
        "error": row.get("error"),
        "app_url": app_url,
    }


def event(row: dict[str, Any], *, with_id: bool = False) -> dict[str, Any]:
    out = {"seq": row["seq"], "at": iso(row["at"]), "agent": row["agent"], "kind": row["kind"],
           "title": row["title"], "message": row["message"], "detail": row.get("detail") or {}}
    if with_id:
        out = {"id": row["id"], "run_id": row["run_id"], **out}
    return out


def markers(row: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for col, label in (("broken_at", "Broken"), ("detected_at", "Detected"),
                       ("approved_at", "Approved"), ("fixed_at", "Fixed")):
        if row.get(col) is not None:
            out.append({"at": epoch(row[col]), "label": label})
    return out


def _norm(path: str | None) -> str:
    return (path or "").replace("\\", "/").lstrip("./").lower()


def report_extras(row: dict[str, Any], reveal: dict[str, Any] | None) -> dict[str, Any]:
    diag = row.get("diagnosis") or None
    found = (
        {"service": diag.get("service"), "file": diag.get("file"),
         "root_cause": diag.get("root_cause")}
        if isinstance(diag, dict) else None
    )
    if not is_terminal(row["status"]):
        return {"broken": None, "found": found, "match": None,
                "hidden_reason": "The break stays hidden until the run ends"}
    if reveal is None:
        return {"broken": None, "found": found, "match": None,
                "hidden_reason": "The record of the break is not available"}
    broken = {k: reveal[k] for k in ("service", "file", "fault_type", "description", "diff",
                                     "method")}
    match = (
        {"service": (found["service"] or "") == broken["service"],
         "file": _norm(found["file"]) == _norm(broken["file"])}
        if found else None
    )
    return {"broken": broken, "found": found, "match": match, "hidden_reason": None}


def _mean(values: list[float]) -> float | None:
    return round(fmean(values), 1) if values else None


def analytics(rows: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Aggregates over recorded rows only. Cancelled and unfinished runs are
    left out of rates, because they say nothing about the agents."""
    done = [r for r in rows if r["status"] in ("fixed", "failed", "rejected")]
    n = len(done)
    fixed = sum(r["status"] == "fixed" for r in done)
    ttd = [(r["detected_at"] - r["broken_at"]).total_seconds()
           for r in rows if r.get("detected_at") and r.get("broken_at")]
    ttr = [(r["fixed_at"] - r["broken_at"]).total_seconds()
           for r in rows if r.get("fixed_at") and r.get("broken_at")]

    by_tb: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in done:
        by_tb[r["testbed_id"]][0] += 1
        by_tb[r["testbed_id"]][1] += r["status"] == "fixed"
    by_fault: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        if r.get("fault_type"):
            by_fault[r["fault_type"]][0] += 1
            by_fault[r["fault_type"]][1] += r["status"] == "fixed"
    stage_times: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if is_terminal(r["status"]):
            for name, span in stage_spans(r.get("stage_marks") or [],
                                          r.get("status_history") or [], r.get("ended_at"),
                                          now).items():
                stage_times[name].append(span["duration_s"])
    return {
        "totals": {"runs": n, "fixed": fixed,
                   "failed": sum(r["status"] == "failed" for r in done),
                   "rejected": sum(r["status"] == "rejected" for r in done),
                   "fix_rate": round(fixed / n, 3) if n else None,
                   "mttd_s": _mean(ttd), "mttr_s": _mean(ttr)},
        "by_testbed": [{"testbed_id": k, "runs": v[0], "fixed": v[1]}
                       for k, v in sorted(by_tb.items())],
        "by_fault": [{"fault_type": k, "broken": v[0], "fixed": v[1]}
                     for k, v in sorted(by_fault.items())],
        "stage_durations": [{"stage": name, "mean_s": _mean(stage_times[name])}
                            for name, _, _ in STAGES if stage_times.get(name)],
        "recent": [{"id": r["id"], "created_at": iso(r["created_at"]), "status": r["status"],
                    "duration_s": round(((r.get("ended_at") or now) - r["created_at"])
                                        .total_seconds(), 1),
                    "model_calls": r.get("model_calls", 0), "steps": int(r.get("steps") or 0)}
                   for r in rows[:20]],
    }
