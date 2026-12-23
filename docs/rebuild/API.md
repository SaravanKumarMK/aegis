# Public API

Base path `/api`. JSON. No login. Every mutation needs header
`X-Aegis-Session: <token>` from `POST /api/session`. Errors are
`{"error": {"code": "...", "message": "plain English"}}` with a 4xx/5xx status.
Times are ISO 8601 UTC strings unless named `*_s` (seconds) or `*_ms`, or are
epoch floats named `at` inside probe and sample objects.

## GET /api/status

```json
{
  "services_online": true,
  "offline_message": null,
  "llm_configured": true,
  "strip": "healthy | broken | investigating | awaiting_approval | fixing | fixed | failed | idle",
  "testbeds": [
    {"id": "voting", "name": "Voting app", "summary": "one sentence",
     "services": [{"name": "vote", "language": "Python", "breakable": true}],
     "approx_memory_mb": 600, "approx_start_s": 40}
  ],
  "testbed": {
    "active": "voting", "phase": "running",
    "progress": [{"step": "Building vote", "status": "done", "detail": "", "at": 1766500000.0}],
    "services": [{"name": "vote", "state": "running", "health": "healthy", "restarts": 0}],
    "app_url": "http://localhost:8090/app/", "results_url": "http://localhost:8090/results/"
  },
  "session": {"held": true, "mine": true, "seconds_left": 840},
  "active_run_id": "run_01...",
  "caps": {"demos_left_today": 17, "model_calls_left_today": 320}
}
```

When the testbed agent is unreachable: `services_online: false`,
`offline_message: "Aegis works only while its demo services are turned on. They are off right now."`,
`testbed: null`. The API decides `mine` from the `X-Aegis-Session` header.

## Session

* `POST /api/session` -> `201 {"token": "...", "seconds_left": 900}` or
  `409 {"error": {"code": "BUSY", "message": "Someone is running a demo"}, "seconds_left": 312}`.
  Calling again with a valid own token refreshes it.
* `DELETE /api/session` -> `204`, resets the testbed.

## Demo actions (need session)

* `POST /api/demo/start {"testbed_id": "voting"|"boutique"}` -> `202 {"ok": true}`
* `POST /api/demo/break` -> `202 {"run_id": "run_..."}` (testbed must be running, no active run)
* `POST /api/demo/reset` -> `202 {"ok": true}`
* `POST /api/runs/{id}/approve` -> `202 {"ok": true}` (status must be `awaiting_approval`)
* `POST /api/runs/{id}/reject` -> `202 {"ok": true}`

## Runs

`GET /api/runs?status=&testbed=&q=&limit=50&before=` ->
`{"runs": [RunSummary], "next_before": "..."|null}`

```json
RunSummary = {
  "id": "run_...", "testbed_id": "voting", "status": "awaiting_approval",
  "strip": "awaiting_approval", "attempt": 1, "outcome": null,
  "created_at": "...", "ended_at": null, "duration_s": 182.4,
  "model_calls": 14, "headline": "Votes are not reaching the database"
}
```

`GET /api/runs/{id}` -> `RunSummary` plus

```json
{
  "stages": [{"name": "detect", "label": "Detect", "started_at": "...", "ended_at": "...", "duration_s": 12.1}],
  "diagnosis": {"root_cause": "...", "service": "worker", "file": "worker/Program.cs",
                "explanation": "plain English", "confidence": "high|medium|low|unknown",
                "evidence": [{"id": "ev_1", "summary": "...", "source": "logs:worker"}]} | null,
  "patch": {"summary": "plain English", "diff": "unified diff", "files": ["worker/Program.cs"]} | null,
  "test_result": {"ok": true, "build_ok": true, "probe_before": Probe, "probe_after": Probe,
                  "tests": [{"name": "...", "ok": true, "detail": ""}], "reproduced": true} | null,
  "verification": {"ok": true, "probe_after": Probe, "rolled_back": false} | null,
  "error": null,
  "app_url": "http://localhost:8090/app/"
}
Probe = {"ok": false, "at": 1766500000.0,
         "steps": [{"name": "Cast a vote", "ok": false, "status": 500, "latency_ms": 41.2, "detail": "..."}]}
```

`GET /api/runs/{id}/events?after=0` ->
`{"events": [{"seq": 1, "at": "...", "agent": "detect", "kind": "step", "title": "...", "message": "...", "detail": {}}], "status": "investigating", "strip": "investigating"}`

`GET /api/runs/{id}/samples` ->
`{"samples": [{"at": 1766500000.0, "ok": true, "latency_ms": 42.0, "failed": []}],
  "markers": [{"at": 1766500010.0, "label": "Broken|Detected|Approved|Fixed"}]}`

`GET /api/runs/{id}/report` -> run detail plus

```json
{
  "broken": {"service": "...", "file": "...", "fault_type": "...", "description": "...", "diff": "...", "method": "llm|mutation"} | null,
  "found": {"service": "...", "file": "...", "root_cause": "..."} | null,
  "match": {"service": true, "file": true} | null,
  "hidden_reason": "The break stays hidden until the run ends" | null
}
```

`broken` is null until the run is terminal.

## Analytics and logs

`GET /api/analytics` ->

```json
{
  "totals": {"runs": 12, "fixed": 9, "failed": 2, "rejected": 1, "fix_rate": 0.75,
             "mttd_s": 21.5, "mttr_s": 410.2},
  "by_testbed": [{"testbed_id": "voting", "runs": 7, "fixed": 6}],
  "by_fault": [{"fault_type": "comparison_flip", "broken": 4, "fixed": 3}],
  "stage_durations": [{"stage": "detect", "mean_s": 18.0}],
  "recent": [{"id": "run_...", "created_at": "...", "status": "fixed", "duration_s": 300.0, "model_calls": 18, "steps": 31}]
}
```

`GET /api/events?q=&agent=&kind=&run_id=&limit=100&before_id=` ->
`{"events": [{"id": 1, "run_id": "run_...", "seq": 3, "at": "...", "agent": "...", "kind": "...", "title": "...", "message": "...", "detail": {}}], "next_before_id": 0|null}`

`GET /api/testbed/probe` -> `Probe` (live, runs a fresh probe, rate limited) or 409 when no testbed runs.
