"""Random break-and-fix evaluation through the public API only.

Drives exactly what a visitor does (claim a session, start a testbed, break it,
wait, approve, wait, read the report), so the numbers measure the product, not
a test harness. Nothing here knows what the breaker will do: the fault is chosen
at random inside the testbed agent and only read back from the report after the
run has ended.

    backend/.venv/Scripts/python.exe eval/run_eval.py --testbed voting --runs 10

Appends one JSON line per run to eval/results/<testbed>.jsonl.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"fixed", "failed", "rejected", "cancelled"}
RESULTS = Path(__file__).parent / "results"


class Client:
    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base, timeout=30)
        self.token: str | None = None

    def _headers(self) -> dict[str, str]:
        return {"X-Aegis-Session": self.token} if self.token else {}

    def get(self, path: str) -> Any:
        # GETs are idempotent: ride out a dropped connection or a brief restart
        # (bounded) instead of abandoning a run that is still going.
        for attempt in range(6):
            try:
                r = self.http.get(path, headers=self._headers())
                if r.status_code < 500:
                    r.raise_for_status()
                    return r.json()
            except httpx.TransportError:
                if attempt == 5:
                    raise
            time.sleep(min(2 ** attempt, 15))
        r.raise_for_status()
        return r.json()

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        # A reset or another visitor's run is a wait, not a failure: retry
        # for up to 15 minutes, which also covers a session expiry reset.
        deadline = time.time() + 900
        while True:
            r = self.http.post(path, json=body or {}, headers=self._headers())
            code = r.json().get("error", {}).get("code") if r.status_code == 409 else None
            if code not in ("RESETTING", "BUSY", "WRONG_PHASE") or time.time() > deadline:
                break
            time.sleep(10)
        if r.status_code >= 400:
            raise RuntimeError(f"{path} -> {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None

    def session(self) -> None:
        deadline = time.time() + 1200
        while time.time() < deadline:
            r = self.http.post("/api/session", headers=self._headers())
            if r.status_code == 201:
                self.token = r.json()["token"]
                return
            time.sleep(10)
        raise RuntimeError("could not get a demo session")


def wait_for(c: Client, pred: Any, timeout_s: float, what: str) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last: dict[str, Any] = {}
    while time.time() < deadline:
        last = c.get("/api/status")
        if pred(last):
            return last
        time.sleep(3)
    raise TimeoutError(f"timed out waiting for {what}: {json.dumps(last)[:400]}")


def one_run(c: Client, testbed: str) -> dict[str, Any]:
    c.session()
    st = c.get("/api/status")
    tb = st.get("testbed") or {}
    if tb.get("active") != testbed or tb.get("phase") != "running":
        c.post("/api/demo/start", {"testbed_id": testbed})
        wait_for(
            c,
            lambda s: (s.get("testbed") or {}).get("active") == testbed
            and (s.get("testbed") or {}).get("phase") == "running",
            900,
            "testbed running",
        )
    t0 = time.time()
    run_id = c.post("/api/demo/break")["run_id"]
    approved = False
    while True:
        run = c.get(f"/api/runs/{run_id}")
        if run["status"] == "awaiting_approval":
            # The evaluator approves every tested fix: it measures whether the
            # agents' own tested patch holds up, not a human's judgement.
            c.post(f"/api/runs/{run_id}/approve")
            approved = True
        if run["status"] in TERMINAL:
            break
        if time.time() - t0 > 3600:
            raise TimeoutError(f"run {run_id} did not finish in an hour")
        c.get("/api/status")  # keeps the session alive like a watching visitor
        time.sleep(5)
    report = c.get(f"/api/runs/{run_id}/report")
    broken = report.get("broken") or {}
    found = report.get("found") or {}
    return {
        "run_id": run_id,
        "testbed": testbed,
        "status": report["status"],
        "outcome": report.get("outcome"),
        "approved": approved,
        "attempts": report.get("attempt"),
        "duration_s": round(time.time() - t0, 1),
        "model_calls": report.get("model_calls"),
        "stages": {s["name"]: s.get("duration_s") for s in report.get("stages", [])},
        "broken": {k: broken.get(k) for k in ("service", "file", "fault_type", "method")},
        "found": {k: found.get(k) for k in ("service", "file")},
        "match": report.get("match"),
        "error": report.get("error"),
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testbed", required=True, choices=["voting", "boutique"])
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--api", default="http://localhost:8300")
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{args.testbed}.jsonl"
    c = Client(args.api)
    for i in range(args.runs):
        try:
            rec = one_run(c, args.testbed)
        except Exception as exc:  # noqa: BLE001 - recorded, never hidden
            rec = {"testbed": args.testbed, "status": "harness_error", "error": str(exc)[:500],
                   "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"[{i + 1}/{args.runs}] {rec.get('run_id', '-')} {rec['status']} "
              f"{rec.get('duration_s', '-')}s broken={rec.get('broken')} found={rec.get('found')}")
        try:
            c.post("/api/demo/reset")
            time.sleep(5)
        except RuntimeError as exc:
            print(f"reset failed: {exc}", file=sys.stderr)
    # Free the demo for the next visitor or evaluator now, not after the
    # 15 minute idle expiry.
    if c.token:
        try:
            c.http.delete("/api/session", headers=c._headers())
        except httpx.HTTPError as exc:
            print(f"could not end the session: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
