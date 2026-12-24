# Evaluation

Status on 24 Dec 2026: the evaluation the brief asks for (at least 10 random
break-and-fix runs per testbed) is **not complete**. 8 runs were recorded
through the platform: 7 on the voting app and 1 on Online Boutique. No success
rate is claimed for the batch the brief asks for. This page records what was
measured, what failed and how to run the rest.

## Method

`eval/run_eval.py` drives the public API exactly as a visitor would: take the
session, start the testbed, press Break, wait, approve every fix the agents
tested, read the report. Each run appends one JSON line to
`eval/results/<testbed>.jsonl` with the outcome, the stage timings, the model
call count, what was broken (from the report after close) and what the agents
found.

```bash
backend/.venv/Scripts/python.exe eval/run_eval.py --testbed voting --runs 10
backend/.venv/Scripts/python.exe eval/run_eval.py --testbed boutique --runs 10
```

## What was measured

### Testbed agent, signed calls by hand (both testbeds)

| | Voting app | Online Boutique |
|---|---|---|
| Start | 223 s cold build | 49 s, images pre-pulled |
| Journey probe, healthy | 5 of 5 steps pass | 6 of 6 steps pass |
| Verified break | 47 s, attempt 2 (`result` read `PORT` as `PORTS`) | 175 s, attempt 2 (catalogue check in `recommendationservice` inverted) |
| Probe after break | fails at "result page loads" | fails at "product page shows no recommendations" |
| Reveal before close | refused (409) | refused (409) |
| Patch test in candidate copy | 26 s, passes, nothing left behind | 106 s (Python), passes |
| Apply, rollback, apply | running, broken, running | apply 79 s, running; reset 38 s |
| Memory | 199 MiB, 5 containers | 291 MiB, 11 containers |

### First full run through the platform (voting, real Gemini)

`run_01MAJYB1X78YETS03S81MMZ3K2`, on the full local stack:

* Break: the model returned a server error, so the breaker used a mutation
  operator. Verified on attempt 1 in 106 s.
* Detect: "vote reaches the database" fails, every container still running.
* Investigate and Diagnose: blamed the worker's database write.
* Fix: read `worker/Program.cs` and changed the SQL update in `UpdateVote`.
* Test: reproduced the failure first, then built the patched worker in an
  isolated copy. The patch test hit its deadline after about 14 minutes (C#
  build on a heavily loaded machine), and the run was cancelled when the
  evaluator lost its session. **Outcome: not fixed.**

### Recorded runs (real Gemini, full local stack)

Every run is a line in `eval/results/<testbed>.jsonl`. "Found" is the file
the agents named; "broken" comes from the report after the run closed.

| Run | Testbed | Broken | Found | Outcome | Time |
|---|---|---|---|---|---|
| `run_01MAK3H2V86ZZS51C5NV0WQH2W` | voting | `result/server.js`, wrong env var (mutation) | same file | fixed | 148 s |
| `run_01MAK4KGCB3G1J1K36SNZK63P6` | voting | `worker/Program.cs`, comparison flip (model) | same file | fixed | 324 s |
| `run_01MAK4ZTFKJQE1N2RXZ3W8SMJV` | voting | `worker/Program.cs`, serialisation key (mutation) | same file | fixed | 380 s |
| `run_01MAK5DTV6Q65CAGFYW3SW3QTD` | voting | `vote/app.py`, bad query (model) | `worker/Program.cs` | stopped, TIMEOUT | 1099 s |
| `run_01MAK7D96F9X1GXMGMKXMNMQWR` | boutique | `src/frontend/main.go`, wrong env var (model) | `src/checkoutservice/main.go` | not fixed, no fix passed its test | 1244 s |
| `run_01MAK9GR1KYEN3M3KAQZ9BZF2J` | voting | `worker/Program.cs`, comparison flip (model) | same file | fixed | 333 s |
| `run_01MAK9W996QKZ0TW5JKVYBQ467` | voting | `vote/app.py`, bad query (model) | same file | fixed | 245 s |
| `run_01MAKA4WC94FF4F6GDDFW4EVVM` | voting | `worker/Program.cs`, comparison flip (model) | same file | fixed | 266 s |

Voting app: 6 of 7 fixed, median 295 s to fixed, 9 to 16 model calls a run.
Every fixed run named the broken file. Online Boutique: 0 of 1.

Both failures blamed the wrong service. A patch to the wrong service leaves
the candidate copy broken, so each journey probe on it ran to its deadline.
The candidate probe loop counted attempts but not wall time, so it outlasted
the 900 s patch-test job and the voting run stopped with TIMEOUT. The loop now
stops on the wall clock as well (180 s for a candidate) and returns the last
failing step; the three runs after that change were all fixed. On Online
Boutique all three fixes failed their candidate test, so nothing was offered
for approval, which is the honest outcome.

Earlier, the first batch of 10 voting runs produced no results: the evaluator
treated the "demo is being reset" answer as a failure. It now waits, and
those records were removed.

## Why the batch is missing

The Docker engine hung for about 3.5 hours and had to be force-restarted, and
other projects' evaluation jobs kept the machine's memory and CPU saturated
for most of the session (Python imports took 30 s). Runs that build C# or Java
candidates are slow under that load.

## Breakable services

Every language in both testbeds is breakable. One service is excluded:
`emailservice` (Online Boutique), because checkout swallows a failed
confirmation email, so no user journey can see the fault.

## Not yet verified

* At least 10 runs per testbed with success rate, time to fix and failure
  modes (7 voting and 1 Online Boutique so far).
* A fixed Online Boutique run through the platform.
* The Docker test suite (`pytest -m docker`) and the Postgres integration
  tests on this machine.
* Patch builds for Java and C# within their deadlines.
