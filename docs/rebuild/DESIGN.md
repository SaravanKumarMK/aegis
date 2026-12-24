# Aegis design

Source of intent: [aegis.md](../../aegis.md). This file is the contract every
component is built against. Where code and this file disagree, fix one of them
in the same commit.

## 1. Shape

```
 browser ──▶ Vercel (Next.js, /api rewrite) ──▶ API (Cloud Run | local :8000)
                                                   │  Postgres (Neon | local pgvector :55433)
                                                   │  JobDispatcher ──▶ runner job (Cloud Run Job | local :8001)
                                                   ▼                         │
                              signed HTTP via ngrok (/agent) or compose net  │
                                                   ▼                         ▼
                                     testbed agent (laptop, Docker socket, :8002)
                                                   │
                                  testbed compose project (one at a time)
 visitor ──▶ proxy (:8090) /app  /results  /agent ─┘
```

* **API** is stateless. Postgres is the only system of record.
* **Runner** executes one job and exits (cloud) or runs a small HTTP server
  that accepts signed dispatches and runs jobs one at a time (local). Same code.
* **Testbed agent** is the only process with the Docker socket. Fixed actions,
  signed requests only. Holds the breaker and its vault.
* `AEGIS_RUNTIME=local|gcp` selects adapters in `aegis.adapters`. Nothing else
  branches on runtime.

## 2. Packages (`backend/src/aegis`)

| Package | Owns |
|---|---|
| `core/` | config, errors, ids, clock, logging, resilience, **signing** |
| `domain/` | enums and pydantic models, no I/O |
| `contracts/` | pydantic request/response models of the testbed agent HTTP API |
| `persistence/` | asyncpg pool, forward-only SQL migrations, repositories |
| `ports.py` | `JobDispatcher`, `SecretsProvider`, `LLM` protocols |
| `adapters/local/`, `adapters/gcp/` | implementations of the ports |
| `clients/testbed.py` | signed async client for the testbed agent |
| `llm/` | Gemini REST client, backoff, budgets, fake for tests |
| `agents/` | the agents and the orchestrator |
| `runner/` | job entry points (`job.py` for Cloud Run Jobs, `app.py` local server) |
| `api/` | FastAPI app, routers, rate limit, daily caps, session lock |
| `testbed/` | the testbed agent service: catalog, docker ops, workspace, probes, breaker, vault |
| `mcp/` | tiny read-only MCP server over runs and events |

Dependency direction: `api`, `runner`, `testbed` depend on everything inward;
`domain` and `contracts` import nothing from outer layers. `agents` never
imports reveal code or anything under `testbed/`.

## 3. Signed requests

`aegis.core.signing`. Headers `X-Aegis-Key-Id`, `X-Aegis-Timestamp`,
`X-Aegis-Nonce`, `X-Aegis-Signature` = hex HMAC-SHA256 of
`METHOD\nPATH?QUERY\nTS\nNONCE\nsha256hex(body)`. Skew 300 s, nonce single use,
bounded cache. Keyring env `AEGIS_SIGNING_KEYS=kid:secret[,kid:secret]`, first
key signs, all verify. Only `GET /health` is unsigned and returns
`{"ok": true, "version": "..."}` and nothing else.

Through the proxy the agent is mounted at `/agent`; the proxy strips the prefix,
so the signed path is always the agent-local path (`/v1/...`).

## 4. Testbed agent API (`aegis.contracts.testbed`)

All bodies JSON. Long operations return `202 {"job_id"}`; poll
`GET /v1/jobs/{job_id}` -> `{"job_id","kind","status":"running|done|failed","result":{...}|null,"error":str|null}`.
Agent jobs are in memory, bounded (200), single docker-mutation lock.

| Method | Path | Body | Result |
|---|---|---|---|
| GET | `/v1/testbeds` | | `[{"id","name","services":[{"name","language","breakable"}],"approx_memory_mb","approx_start_s"}]` |
| GET | `/v1/state` | | `{"active":id|null,"phase":"stopped|starting|running|breaking|broken|patching|stopping|error","progress":[{"step","status","detail","at"}],"services":[{"name","state","health","restarts"}],"app_path":"/app","results_path":"/results"|null,"error":str|null}` |
| POST | `/v1/testbeds/{id}/start` | | 202 job |
| POST | `/v1/testbeds/{id}/stop` | | 202 job |
| POST | `/v1/reset` | | 202 job: stop, restore live source from pristine, drop overrides and vault |
| POST | `/v1/break` | `{"run_id","allow_llm":bool}` | 202 job, result `{"broken":true,"attempts":n}` (never the location) |
| POST | `/v1/runs/{run_id}/close` | | `{"closed":true}` |
| GET | `/v1/runs/{run_id}/reveal` | | 409 unless closed; else `{"service","file","fault_type","description","diff","method":"llm|mutation","attempts"}` |
| POST | `/v1/probe` | | `{"ok","at","steps":[{"name","ok","status","latency_ms","detail"}]}` |
| GET | `/v1/samples?since=epoch` | | `{"samples":[{"at","ok","latency_ms","failed":[step]}]}` (background prober, 5 s, ring of 2000) |
| GET | `/v1/logs?service=&tail=` | | `{"service","lines":[str]}` (tail <= 400, ANSI stripped) |
| GET | `/v1/metrics` | | `{"services":[{"name","state","health","restarts","cpu_pct","mem_mb"}]}` |
| GET | `/v1/source/tree?service=` | | `{"files":[relpath]}` |
| GET | `/v1/source/file?path=&start=&end=` | | `{"path","start","end","total_lines","text"}` (<= 400 lines) |
| POST | `/v1/source/search` | `{"pattern","service":str|null}` | `{"matches":[{"path","line","text"}]}` literal search, <= 100 |
| POST | `/v1/patch/test` | `{"run_id","edits":[{"path","search","replace"}]}` | 202 job, result `{"applied","diff","build_ok","build_log_tail","probe_before","probe_after","tests":[{"name","ok","detail"}],"ok"}` |
| POST | `/v1/patch/apply` | same | 202 job, result `{"applied","diff","build_ok","probe_after","ok"}` |
| POST | `/v1/patch/rollback` | `{"run_id"}` | 202 job, result `{"rolled_back","probe_after"}` |

Paths are relative to the testbed root (`src/cartservice/...` or `vote/app.py`).

### Isolation (aegis.md §4)

* Workspace volume: `/work/pristine/<tb>` (copied from the image, never exposed),
  `/work/live/<tb>` (running source, what agents read), `/work/scratch/<job>`.
* Vault volume `/vault/<run_id>.json`: break record. No endpoint reads it except
  `reveal`, which refuses until `close`. Not logged, not in any job result.
* Source endpoints serve only `/work/live/<tb>`, reject `..`, absolute paths,
  symlinks, dotfiles, `.git`, `*.orig`, `*.rej`, `*.bak`, `*~`. The image has no
  `.git` (dockerignore). Tests prove each.
* The breaker writes the mutated file in place, no backup next to it.
  Pristine is the reset source.

### Patches (aegis.md §6)

* Edits must target existing files under the live testbed with allowed source
  extensions (`.py .js .cs .go .java .html`), never Dockerfiles, manifests,
  lockfiles or dotfiles. `search` must match exactly once.
* Test: scratch copy, apply, `docker build` the affected service, run a
  **candidate** compose project on an `internal: true` network with memory/CPU
  caps, no ports, no volumes, no secret env; probe it from the agent (attached
  to that network), tear it down.
* Apply: snapshot touched files to `/work/snapshots/<run_id>`, apply, rebuild
  and recreate the affected service, probe. Rollback restores the snapshot and
  rebuilds.

### Probes

User journeys, not health checks.
* Voting: vote page loads; casting a vote returns the voted state; the vote
  reaches Postgres within 15 s; result page loads and its socket.io feed reports
  scores.
* Online Boutique: home lists products; product page renders with an ad and
  recommendations; add to cart; cart shows item; change currency; checkout
  completes with an order id.

### Breaker

Random service among `breakable`, random source file of that service, then:
1. LLM (Gemini) invents a realistic bug as `{"search","replace","fault_type","description"}`
   against the given file, when a key is configured.
2. Fallback mutation operators: comparison flip, arithmetic flip, off-by-one,
   wrong env var name, wrong port, bad SQL/query string, removed null/error check,
   broken serialisation key. Location chosen at random among matches.

Verify: service builds; it starts when the fault type intends it to; the journey
probe fails. Otherwise restore and retry (max 6). Record to vault.

## 5. Control plane data (`persistence/migrations/001_init.sql`)

`sessions`, `runs`, `run_events`, `probe_samples`, `jobs`, `daily_usage`,
`run_reveals` (written by the API only after a run is terminal). pgvector
extension created for Neon parity.

Run status (`domain.RunStatus`): `breaking, broken, detecting, investigating,
diagnosing, fixing, testing, awaiting_approval, applying, verifying, fixed,
failed, rejected, cancelled`. Status strip maps them to Healthy / Broken /
Investigating / Awaiting approval / Fixing / Fixed / Failed.

Event (`run_events`): `seq, at, agent (detect|investigate|diagnose|fix|test|approve|apply|verify|system|breaker), kind (step|thought|tool|model_wait|result|error|stage), title, message (plain English), detail jsonb`.

## 6. Jobs

* `investigate {run_id, attempt, learnings}`: break (attempt 1 only) -> detect ->
  investigate -> diagnose -> fix -> test -> `awaiting_approval` | `failed`.
* `apply {run_id}`: apply -> verify; pass -> `fixed`, close, reveal; fail ->
  rollback, then `investigate` with attempt+1 and what was learned, up to
  `AEGIS_MAX_FIX_ATTEMPTS` (3), then `failed`.
* `reset {session_id}`.

`JobDispatcher.dispatch(job)`: local inserts the `jobs` row and POSTs a signed
`/jobs/{id}` to the runner; the runner also sweeps `queued` rows at boot. GCP
creates a Cloud Task whose HTTP target is
`POST https://run.googleapis.com/v2/projects/P/locations/L/jobs/J:run` with an
OAuth token and `overrides.containerOverrides[0].env=[{AEGIS_JOB_ID}]`.

## 7. Public API (no login, rate limited, fixed actions only)

Session token in `X-Aegis-Session` for every mutation. One session holds the
testbed; others get `409 {"busy":true,"seconds_left"}`. Expiry is lazy (checked
on requests), 15 min inactivity, then a reset job.

| Method | Path |
|---|---|
| GET | `/api/status` (testbed agent health cached 20 s, session, active run, strip, caps, llm configured) |
| POST/DELETE | `/api/session` |
| POST | `/api/demo/start {testbed_id}`, `/api/demo/break`, `/api/demo/reset` |
| POST | `/api/runs/{id}/approve`, `/api/runs/{id}/reject` |
| GET | `/api/runs`, `/api/runs/{id}`, `/api/runs/{id}/events?after=`, `/api/runs/{id}/samples`, `/api/runs/{id}/report` |
| GET | `/api/analytics`, `/api/events?q=&agent=&kind=` |
| GET | `/api/testbed/probe` (latest probe for the proof panel) |

Caps: `AEGIS_DAILY_DEMO_CAP` (20), `AEGIS_DAILY_MODEL_CALL_CAP` (400),
`AEGIS_RUN_MODEL_CALL_BUDGET` (60). Rate limit: token bucket per client IP per
instance plus the daily caps in Postgres.

## 8. Agents

A shared bounded tool loop (`agents/loop.py`): the model returns JSON
`{"thought","action","args"}` or `{"thought","final":{...}}`. Tools are typed
wrappers over `clients/testbed.py` read endpoints only. Every step is an event
in plain English. Testbed text enters prompts inside `<untrusted>` blocks with
an instruction that it is data. Budgets are enforced by the orchestrator.

* Detect: probe, samples, metrics -> which journey step fails, which service is unhealthy.
* Investigate: logs, source tree, file reads, search; hypotheses with evidence ids.
* Diagnose: `{root_cause, service, file, explanation, confidence: high|medium|low|unknown, evidence:[ids]}`; `unknown` ends the run honestly.
* Fix: edits `[{path, search, replace}]` plus a plain-English summary.
* Test: reproduce (live probe fails on the same step), then `patch/test`; must pass.
* Apply/verify: deterministic, no model.

LLM: Gemini REST `v1beta/models/{model}:generateContent`, header
`x-goog-api-key`, `generationConfig.responseMimeType=application/json` and
`responseJsonSchema`. 429/5xx -> full-jitter backoff, emits a `model_wait`
event. Default model `gemini-3.5-flash-lite` (1.6 s per call measured 2026-12-24), fallback
`gemini-4-hydrogen`. `gemini-3.8-flash` returned server errors on the free tier that day
(all listed free of charge on 2026-12-23).

## 9. Frontend

Next.js app router. `/` minimal landing; `/demo`, `/live`, `/report/[id]`,
`/analytics`, `/logs`. Persistent status strip. Polls `/api/status` every 3 s
and run events every 1.5 s. `/api/*` rewrites to `AEGIS_API_URL`.
Fonts: body `"OpenAI Sans", Inter, system-ui`, hero and section headings
`"SF Pro Display", -apple-system, BlinkMacSystemFont, "Inter Display"`.
Copy rules: no em dashes, no full stops in headings, no eyebrow labels.

## 10. Local deployment

Root `compose.yaml`: `postgres` (pgvector, 55433), `api` (8000), `runner`
(8001), `testbed-agent` (8002, Docker socket, workspace and vault volumes),
`proxy` (nginx, 8090), `web` (3000). Docker shows Aegis as exactly two compose
projects: `aegis` (the services above) and `aegis-testbed`, the one testbed
the agent runs, attached to network `aegis-edge` with aliases `tb-app` (port
8080) and `tb-results`. Both testbeds use the project name `aegis-testbed`
(one runs at a time; the running app service tells them apart after a
restart). Patch-test candidates run inside `aegis-testbed` as `cand-`
services on their own internal network and are removed by service, never by
project; `docker run` test containers carry the same project label.
`start-aegis.bat` / `stop-aegis.bat`.

## 11. Decisions

* **No LangGraph.** A run pauses for a human for minutes and the cloud runner
  is a job that exits. The state machine is persisted rows and two job kinds,
  which is simpler to reason about than a checkpointed graph.
* **Breaker in the testbed agent.** It needs the source, a build and a probe,
  all of which live on the laptop, and keeping the record there keeps it away
  from the cloud agents by construction.
* **Edits as exact search/replace.** Models produce these far more reliably than
  unified diffs; the agent renders the diff.
* **Background prober on the laptop**, not in the cloud, so idle cloud cost stays zero.
