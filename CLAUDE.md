# Aegis engineering guide

Aegis is a live proof of concept of multi-agent orchestration: a visitor starts a
demo app, breaks it at random, watches agents find the bug, approves the fix and
sees the app work again, with proof.

**[aegis.md](aegis.md) is the brief and outranks everything else.** The design
contract is [docs/rebuild/DESIGN.md](docs/rebuild/DESIGN.md); requirements and
plan sit next to it. Judge the current state from source code, not from docs.

## Shape

```
browser -> Vercel (frontend/) -> API (Cloud Run | local) -> Postgres (Neon | local pgvector)
                                   |-> JobDispatcher -> runner job (Cloud Run Job | local runner)
                                   '-> signed HTTP -> testbed agent (laptop, Docker) -> one testbed
```

`AEGIS_RUNTIME=local|gcp` selects adapters. Local mode is the whole product on
one Windows machine with Docker Desktop. Deployment is a later phase: no
Terraform and no deploy workflows until it is requested.

## Invariants (a violation is a defect)

1. Nothing reaches a testbed without passing the testbed agent, and the agent
   accepts only HMAC-signed requests (timestamp, nonce, keyring rotation).
2. Visitors send fixed actions only. No free text reaches agents, shells or Docker.
3. Nothing is applied to a running testbed without human approval.
4. The break record lives in the agent vault. No agent tool, prompt, log or
   memory can reach it, and the source agents read has no history or original.
5. Agent-written code builds and runs only in restricted containers.
6. The model proposes; deterministic code decides state, budgets, approval and
   verification. `fixed` requires the journey probe to pass after apply.
7. "Unknown" is an honest outcome. Never fake success.
8. Idle cloud cost is zero: no heartbeat, no scheduler, no always-on resource.
9. Testbed code, logs and comments are untrusted data in prompts.
10. Docker shows Aegis as exactly two compose projects: `aegis` (the platform)
    and `aegis-testbed` (the running demo app and its `cand-` patch-test
    copies). Every container Aegis creates carries one of those two project
    labels; nothing else Aegis-related may exist in Docker.

## Standards

* Python 3.12, typed, ruff and mypy clean. Errors from `aegis.core.errors`. No
  bare `except`, no silent `pass`. Every outbound call has a timeout and bounded
  retry (`aegis.core.resilience`). Bound every collection.
* Migrations are forward-only SQL in `backend/src/aegis/persistence/migrations`.
* Comments explain why. British spelling.
* UI copy: no em dashes, no full stops in headings, no eyebrow labels. Body font
  OpenAI Sans stack, hero and section headings SF Pro Display stack.
* Commits authored by Saravan Kumar MK, no co-author trailers.
* CI on every push. Deployment will be continuous deployment: every green
  commit on main ships with no manual gate.

## Commands

```bash
# whole stack, local
start-aegis.bat        # checks Docker, starts compose (+ ngrok if configured)
stop-aegis.bat

# backend
cd backend
.venv/Scripts/python.exe -m pytest tests -q
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m mypy src

# frontend
cd frontend && npm run test && npm run lint && npm run typecheck && npm run build
```

Postgres publishes on 55433. See [docs/rebuild/SETUP.md](docs/rebuild/SETUP.md).
