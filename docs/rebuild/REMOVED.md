# What the rebuild removed

Each group went in its own commit.

| Commit | Removed | Why |
|---|---|---|
| `d886582` | `PRD.md`, `ESD.md`, `AIArchitecture.md`, `Aegis_UIUX_Spec.md`, `PROJECT_AUDIT.md`, `AGENTS.md`, the whole old `docs/` tree (HLD, LLD, AWS cost and architecture, runbooks, scale-to-zero plans), `.codex/` | Superseded by [aegis.md](../../aegis.md) and this folder |
| `adcfd4c` | `frontend/src` (22 pages: console, marketing, war room, graph views, approvals, settings) and Firebase sign-in | The new flow has five screens and no login |
| `c347b2b` | Backend packages `agents` (LangGraph horizon brain), `evaluation`, `evidence`, `execution`, `graph` (Neo4j), `integrations` (GitHub, Slack, LangSmith, BFL, Nimble), `mcp` (36-tool boundary), `memory`, `policy`, `retrieval`, `telemetry` (Prometheus, Loki, Tempo, OTel), `verification`, `worker`, `container.py`, `core/keyring.py`, old `core/config.py`; old tests and migrations; `eval/` scripted benchmark scenarios; `workload/` instrumented image; `infra/docker`, `infra/otel`, `infra/prometheus`; `Makefile`; seed and fault-injection scripts | Replaced by the testbed agent, random breaker, job runner and new agents. Seeded incidents and scripted scenarios would hint at answers |
| `f4e70e4` | `core/ssm_env.py`, `api/lambda_handler.py`, `Dockerfile.lambda`, old `backend/Dockerfile`, `scripts/smoke_bedrock.py`, all of `infra/terraform` (bootstrap, staging, production, hackathon, scale-zero) and nine CI and deploy workflows | GCP adapters replace the AWS pieces; deployment is a later phase |
| `203a4b2`, `b948638` | Python: `firebase-admin`, `anthropic[bedrock]`, `boto3`, `mangum`, `neo4j`, `redis`, `langgraph`, `langchain-*`, `langsmith`, OpenTelemetry, `prometheus-client`, `sse-starlette`, `tenacity`. Frontend: 154 packages (Firebase, d3, cmdk, unused Radix) | Not used by the new code |
| `21aae81` | `.trivyignore` | Accepted findings for the removed stack |

Kept: `core/` errors, ids, clock, logging and resilience; an MCP server, now a
small read-only one over runs and events.

## Local files moved out of the repository

* Old Terraform working directories, including local state for the AWS
  hackathon and scale-zero environments, were moved intact to
  `C:\dev\aegis-legacy\terraform`. They were never committed. Keep them until
  any AWS resources they describe are destroyed: the state is what
  `terraform destroy` needs.
* Untracked old notes and caches (`audit-prompt.md`, `.impeccable/`,
  `.last_incident`, old eval reports) were moved out of the working tree.
