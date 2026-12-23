# Aegis

Break a real app at random, watch a team of AI agents find the bug, approve
their fix and see the app work again, with proof.

Live site: https://aegis-ai-sre-platform.vercel.app/

## What happens in a demo

1. Pick a demo app (the Docker voting app or Google's Online Boutique) and start it.
2. Use it. It works.
3. Click **Break it**. A breaker picks a service and a line at random and plants a
   real bug in the source, then proves the app now fails a user journey.
4. Watch the agents (Detect, Investigate, Diagnose, Fix, Test) work it out live,
   in plain English. They never see the breaker's record or the original code.
5. Read the cause, the evidence and the diff. Approve or reject.
6. The fix is applied, the service rebuilt and the journey probe rerun. If it
   fails, Aegis rolls back and tries again, up to a limit, then says so honestly.
7. Read the report: what was broken next to what the agents found, probes before
   and after, error rate and latency over time.

## How it is built

| Part | Where it runs | Code |
|---|---|---|
| Frontend | Vercel | [frontend/](frontend) |
| API | Cloud Run, or local | [backend/src/aegis/api](backend/src/aegis/api) |
| Agent runs | Cloud Run Jobs via Cloud Tasks, or a local runner | [runner](backend/src/aegis/runner), [agents](backend/src/aegis/agents) |
| Database | Neon Postgres, or local pgvector | [persistence](backend/src/aegis/persistence) |
| Testbed agent | The owner's machine, Docker | [testbed](backend/src/aegis/testbed) |
| Demo apps | Docker Compose on the same machine | [testbeds/](testbeds) |

Every request to the testbed agent is HMAC signed. Visitors send fixed actions
only. Nothing is applied without approval. Agent-written code builds and runs in
restricted containers. The model is Gemini on its free tier.

Design: [docs/rebuild/DESIGN.md](docs/rebuild/DESIGN.md). Setup:
[docs/rebuild/SETUP.md](docs/rebuild/SETUP.md). Evaluation:
[docs/rebuild/EVAL.md](docs/rebuild/EVAL.md).

## Run it locally

```bat
start-aegis.bat
```

Then open http://localhost:3300. `stop-aegis.bat` stops everything.

## Licences

Aegis is by Saravan Kumar MK. The demo apps under `testbeds/` keep their own
Apache 2.0 licences: [voting app](testbeds/voting-app/LICENSE),
[Online Boutique](testbeds/online-boutique/LICENSE).
