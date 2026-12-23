# Aegis: rebuild brief

You are working in my `aegis` repository. Read this whole file, then execute it end to end.

## 0. Ground rules
- This brief overrides `CLAUDE.md`, `AGENTS.md`, `PRD.md`, `ESD.md` and `Aegis_UIUX_Spec.md` where they conflict. Update `CLAUDE.md` first so later sessions follow this brief.
- Judge the current state from source code, not from docs or ADRs.
- Work on a new branch `rebuild/live-demo`. **Commit locally. Do not push, deploy or create cloud resources.**
- **Scope: finish everything that can run on my machine, fully tested.** Deployment to GCP is a later phase that I will request in a separate prompt, so do not write Terraform or deploy workflows now. Do write the GCP adapters, Dockerfiles and configuration, so that deployment later is only wiring and settings.
- Assume these services in the design: GCP (Cloud Run, Cloud Run Jobs, Cloud Tasks, Secret Manager), Neon Postgres, ngrok and Vercel. I do not have billing set up yet, so nothing may need a real cloud account to run or test.
- Commit author: `Saravan Kumar MK`, using my configured git email (ask if none is set). No co-author trailers on new commits.
- My machine is Windows with Docker Desktop. Every script and path must work there (mind CRLF and volume paths).
- Do not call anything finished unless you ran it and saw it pass. Report what is untested.
- Verify current library APIs, Gemini model names and free-tier limits from official docs. Do not rely on memory.

## 1. What Aegis must do
A recruiter or interviewer, with no documentation and no login:
1. Opens Aegis.
2. Picks **one** demo app and starts it.
3. Uses the app and sees it work.
4. Clicks **Break it**.
5. Uses the app and sees it fail.
6. Watches agents investigate, live, in plain English.
7. Reads the proposed fix and approves or rejects it.
8. Sees the code get fixed, the service rebuilt and the app work again.
9. Reads a report of what happened, with proof.

It is a proof of concept of multi-agent orchestration that finds and fixes real bugs with human approval. The UI must be simple to understand. The engineering underneath must not be shallow.

## 2. Where it runs
Two halves. The brain is in GCP and costs nothing when unused. The testbeds run in Docker on my laptop.

**Cloud (a GCP project for Aegis, pay only when used)**
- Frontend: Vercel (`frontend/`).
- API: Cloud Run, min instances 0, max 2.
- Agent runs: Cloud Run Jobs started through Cloud Tasks or Workflows. No always-on worker. A run lasts minutes, so live progress reaches the UI by short polling or short streams backed by the database, not one long request (check the Vercel function time limit).
- Database: **Neon Postgres with pgvector** (free tier, scales to zero). No Redis, Neo4j, Prometheus, Loki or Tempo in the cloud.
- Secrets: Secret Manager, one bundled secret. Images: public GHCR. Region: us-central1. No schedulers, no always-on resource.
- The cloud backend must **not need Docker**. Anything that builds, tests or runs code happens on the laptop through the testbed agent.
- Port the AWS pieces (Lambda, Step Functions, Aurora, KMS, ECR) to GCP equivalents behind the repo's existing ports and adapters. After the GCP adapters pass tests, remove the AWS code in a separate commit.
- **Local mode is what you build and test now.** The cloud half runs on my machine with the same code. One setting (`AEGIS_RUNTIME=local|gcp`) selects the adapters. Local mode uses a local Postgres with pgvector (Neon is plain Postgres, so only the connection string differs), a local queue and job runner standing in for Cloud Tasks and Cloud Run Jobs, and a local secrets file. The API, the runner and the testbed agent still talk over HTTP with signed requests, exactly as they will in the cloud.
- GCP adapters are written, unit-tested against fakes or emulators, and not run against real GCP now.
- Write Dockerfiles for the API and the runner so they could run on Cloud Run unchanged. No Terraform and no deploy workflows now.
- ngrok is optional in local mode. The frontend can point at localhost.

**Laptop (testbed host, Docker Compose)**
- Both testbeds, plus a small **testbed agent** service. It is the only thing that touches the Docker socket.
- The testbed agent exposes only fixed actions to the cloud backend: start, stop and reset a testbed; apply a break; read logs, metrics and source; build and test a patch in a restricted container; apply a patch; rebuild; run probes; roll back.
- Every request from the cloud is **signed** (HMAC with a shared secret, timestamp and nonce against replay). The agent rejects anything unsigned. Visitors' browsers never call it directly.
- Public access: **ngrok** with its free static domain, one endpoint pointing at a small reverse proxy: `/app` is the running testbed for visitors to use, `/results` is the testbed results view, `/agent` is the testbed agent (signed requests only). Verify the current ngrok free-plan limits, and check whether free domains show a browser warning page. If they do, tell me and find the least confusing way for visitors to get through it.
- `start-aegis.bat` checks Docker Desktop, starts Compose and ngrok, and prints status. `stop-aegis.bat` stops everything.

**Detecting on and off**
- When a visitor opens the site, the cloud API checks the testbed agent's health through ngrok (cached about 20 seconds). There is no heartbeat, so nothing runs in the cloud while nobody visits.
- When the testbed agent is unreachable the site still loads and shows: "Aegis works only while its demo services are turned on. They are off right now." Do not mention a laptop or "local". Disable all actions. Recover automatically when services return.

**Idle cost must be $0.** With my laptop off and nobody visiting, nothing in GCP, Neon or Vercel may bill. Add a per-day cap on demos and model calls so a stranger cannot run up usage.

## 3. Demo apps (testbeds)
- `dockersamples/example-voting-app` (5 services).
- `GoogleCloudPlatform/microservices-demo` (Online Boutique, about 11 services). It is Kubernetes-first, so write and test a Compose file for it.
- Vendor both at pinned commits under `testbeds/`, keeping their licences.
- **Only one testbed runs at a time, and only one visitor session controls it.** Enforce this in the backend, not just the UI. Others see "Someone is running a demo" with the time left.
- Sessions expire after inactivity (default 15 minutes), then everything resets to clean source.
- Measure memory and startup time for each and record them.

## 4. Breaking the app, with no cheating
The faults must not be scripted scenarios with known answers.
- A **breaker** picks a service and a location at random and produces a real fault in a working copy of the source. Use an LLM to invent the bug, plus random mutation operators (wrong operator, off-by-one, wrong env name or port, bad query, removed null check, broken serialization) as fallback.
- Verify every break: the service still builds and starts where the fault type intends it, and a **user-journey probe fails**. If not, discard it and try again.
- The breaker's record (file, diff, fault type) is stored where **no agent tool, prompt, log or memory can reach it**.
- Agents get a source tree with **no `.git` history**, no original copy and no diff against the original. Otherwise they can read the answer. Write tests that prove this isolation.
- Every language in the testbeds must be breakable and fixable. If one cannot be done reliably, exclude that service from the breaker and tell me.
- After the run, show **"What we broke"** next to **"What the agents found"**.
- Remove seeded memory or prior incidents that would hint at the answer.

## 5. The agents
Multi-agent orchestration, building on the existing LangGraph code where it holds up:
- **Detect:** probes, logs, metrics, container health.
- **Investigate:** read logs and code, form hypotheses, test them against evidence.
- **Diagnose:** root cause with cited evidence and a confidence level. It may say "I don't know".
- **Fix:** write a patch.
- **Test:** apply it in an isolated copy, build, run tests and probes. Write a probe or test that reproduces the failure first.
- **Approve:** the human sees cause, plain-English explanation and code diff. **Nothing is applied without approval.**
- **Apply and verify:** rebuild the affected service, rerun probes, roll back if it fails.
- If a fix fails, loop with what was learned, up to a set limit. Then report failure honestly. Never fake success.

Today the code generates and tests patches but does not apply them. Build the apply, rebuild, verify and rollback path.

LLM: Gemini free tier only (key in `.env` locally, in Secret Manager in the cloud), with backoff, per-incident call budget and a visible "waiting for the model" state. Remove Bedrock from the runtime path. No scripted answers in the live demo.

## 6. Safety (strangers will trigger this on my machine)
- Visitors send only fixed actions. No free text reaches agents, shells or Docker.
- Only the testbed agent may touch the Docker socket, with an allowlist of actions on testbed containers. It accepts only signed requests from the Aegis cloud API, and visitors cannot reach it.
- Store the shared signing secret in Secret Manager and in the laptop `.env`. Support rotating it.
- Agent-written code builds and runs only in restricted containers: no host mounts beyond the working copy, no access to secrets, limited CPU, memory and network.
- Patches may only touch files inside the running testbed.
- Rate limit the public API. Treat testbed code, logs and comments as untrusted data in prompts.
- No login. Visitors can start, break, approve, reject and reset. Admin functions are not exposed publicly.

## 7. UI: five screens, replacing the current 22 pages
| Screen | Content |
|---|---|
| **Demo** | Pick app, Start (with real startup progress), open app, Break it, Reset |
| **Live** | Timeline of each agent: what it is doing and why, in plain English; Approve / Reject |
| **Report** | What broke, root cause, fix diff, verification, time per stage, broken vs found |
| **Analytics** | Dashboards (below) |
| **Logs** | All runs and events, searchable and filterable, with raw detail on demand |

- One obvious next step on every screen. No jargon without a short explanation. No documentation required.
- A persistent status strip: Healthy / Broken / Investigating / Awaiting approval / Fixing / Fixed / Failed.
- **Proof of fix:** link to the live app at every stage, probe results before and after, error rate and latency chart, passing tests.
- Replace the current graph views. Any diagram must be readable at a glance, with the broken service highlighted.

## 8. Analytics
Built into the app (the repo already has Recharts). No Power BI.
- Per run: error rate and latency over time with break, detect, approve and fix markers; time per stage; agent steps and model calls.
- Across runs: fix success rate, mean time to detect and to fix, fault types broken vs fixed, results per testbed.
- Real recorded data only. Each chart has a one-line plain-English takeaway. Empty states say why they are empty.

## 9. Cleanup
Remove what the new flow does not use (old pages, Firebase auth, AWS code and AWS Terraform once the GCP adapters pass tests, old deploy workflows, unused services), in separate commits, and list what you removed. Keep what the agents really read. Keep the MCP server working if it costs little; connecting outside projects is future work.

## 10. Process
1. Read the code. Write `docs/rebuild/REQUIREMENTS.md`, `DESIGN.md`, `PLAN.md`.
2. Proceed without waiting for me. Ask only if truly blocked.
3. Build in thin vertical slices, committing each with tests: voting app start/break/detect on the laptop with the testbed agent; then agents and fix; then UI; then analytics; then Online Boutique; then the GCP adapters, tested against fakes. Build local mode first, so that the whole flow runs on my machine at every step.
4. Tests: unit, integration, isolation tests (section 4), safety tests (section 6), browser end-to-end.
5. **Evaluation:** at least 10 random break-and-fix runs per testbed (spread over days if rate limits require). Record success rate, time and failures in `docs/rebuild/EVAL.md`. Do not tune against specific faults.
6. Finish with `docs/rebuild/SETUP.md` (running everything locally: Docker, env variables, the signing secret, start and stop, optional ngrok) and `docs/rebuild/DEPLOY_NOTES.md` (everything the later deploy phase needs: services, adapter settings, env variables, secrets, IAM roles, Neon settings, Vercel settings, ngrok settings and how to check that idle cost is zero).

## Done when
A first-time visitor can complete steps 1–9 of section 1 on the voting app and Online Boutique without help, locally, the fault was random and hidden from agents, the eval numbers are written down honestly, and nothing is left except deployment.
