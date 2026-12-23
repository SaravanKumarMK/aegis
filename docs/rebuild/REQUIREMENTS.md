# Aegis requirements

Derived from [aegis.md](../../aegis.md) on 2026-12-23. Ids are referenced by
tests and by [EVAL.md](EVAL.md).

## Visitor journey

| Id | Requirement |
|---|---|
| J1 | A visitor with no login and no docs opens Aegis and reaches the demo in one click |
| J2 | Picks one of two demo apps and starts it, seeing real startup progress |
| J3 | Opens the running app and uses it |
| J4 | Clicks Break it; the app visibly fails |
| J5 | Watches agents investigate live, in plain English |
| J6 | Reads cause, explanation and diff, then approves or rejects |
| J7 | Sees the fix applied, the service rebuilt and the app working again |
| J8 | Reads a report with proof: probes before and after, error rate and latency, tests, what was broken next to what was found |

## Functional

| Id | Requirement |
|---|---|
| F1 | Testbeds: example-voting-app and Online Boutique, vendored at pinned commits with licences |
| F2 | One testbed at a time, one controlling session, enforced in the backend; others see the time left |
| F3 | Sessions expire after 15 min inactivity, then the testbed resets to clean source |
| F4 | Random breaker: LLM-invented bug or random mutation operator, any breakable service and language |
| F5 | Every break verified: builds, starts as intended, user-journey probe fails; else retried |
| F6 | Agents: detect, investigate, diagnose (may say unknown), fix, test (reproduce first), approve, apply and verify, rollback, bounded retry loop, honest failure |
| F7 | Nothing is applied without human approval |
| F8 | Five screens: Demo, Live, Report, Analytics, Logs; persistent status strip |
| F9 | Analytics from recorded data only, with one-line takeaways and explained empty states |
| F10 | When the testbed host is unreachable the site loads, says the demo services are off and disables actions; recovers automatically |

## Safety

| Id | Requirement |
|---|---|
| S1 | Visitors send fixed actions only; no free text reaches agents, shells or Docker |
| S2 | Only the testbed agent touches Docker, with an allowlist, and only for signed requests |
| S3 | HMAC signature with timestamp and nonce; replay rejected; key rotation supported |
| S4 | Agent-written code builds and runs in restricted containers: no host mounts, no secrets, capped CPU, memory and network |
| S5 | Patches may only touch source files inside the running testbed |
| S6 | The break record is unreachable by agent tools, prompts, logs and memory; source tree has no history or original copy |
| S7 | Public API rate limited; daily caps on demos and model calls |
| S8 | Testbed code, logs and comments are untrusted data in prompts |
| S9 | No admin function is exposed publicly |

## Platform

| Id | Requirement |
|---|---|
| P1 | `AEGIS_RUNTIME=local|gcp` selects adapters; local mode runs the whole flow on one machine |
| P2 | GCP adapters (Cloud Tasks, Cloud Run Jobs, Secret Manager) written and tested against fakes |
| P3 | Dockerfiles for API and runner run on Cloud Run unchanged; the cloud half needs no Docker |
| P4 | Idle cost zero: no always-on cloud resource, no heartbeat, no scheduler |
| P5 | Gemini free tier only, with backoff, per-run budget and a visible waiting state |
| P6 | Works on Windows with Docker Desktop: CRLF safe scripts, no host bind mounts into testbeds |
| P7 | CI on every push; continuous deployment of main is wired in the deploy phase |
