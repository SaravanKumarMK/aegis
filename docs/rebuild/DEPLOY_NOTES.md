# Deploy notes (for the later GCP phase)

Nothing here has been deployed. Everything below is what the deploy phase
needs so that it is wiring and settings only. Delivery model: **continuous
deployment**. Every green CI run on `main` ships to production automatically,
with no manual approval step. Rollback is redeploying the previous image digest.

## Services

| Piece | GCP / vendor | Settings |
|---|---|---|
| Frontend | Vercel, root `frontend/` | Git integration on `main` (already CD). Env `AEGIS_API_URL=https://<api-run-url>` at build time (rewrites are compiled into the build) |
| API | Cloud Run service `aegis-api`, image `backend/Dockerfile.api` | min 0, max 2, 1 vCPU, 512 MiB, concurrency 40, timeout 60 s |
| Runner | Cloud Run Job `aegis-runner`, image `backend/Dockerfile.runner`, command `python -m aegis.runner.job` | 1 task, max retries 0, task timeout 3600 s, 1 vCPU, 512 MiB |
| Dispatch | Cloud Tasks queue `aegis-jobs` in us-central1 | max dispatches 1/s, max concurrent 2, max attempts 3, dispatch deadline 30 s (the task only starts the job) |
| Database | Neon Postgres, free plan | pgvector enabled by migration 001. Pooled connection string with `sslmode=require` |
| Secrets | Secret Manager, one secret `aegis-bundle` | JSON object below |
| Images | GHCR public, `ghcr.io/saravankumarmk/aegis-{api,runner,testbed-agent}` | Tag by commit SHA, deploy by digest |
| Testbed host | Owner's laptop, Docker Compose, ngrok dev domain | Only `testbed-agent` and `proxy` need to run there, plus a testbed |

Region us-central1 everywhere. No Cloud Scheduler, no always-on instance, no
VPC connector, no Redis.

## Environment (API and runner)

```
AEGIS_RUNTIME=gcp
AEGIS_GCP_PROJECT=<project>
AEGIS_GCP_REGION=us-central1
AEGIS_TASKS_QUEUE=aegis-jobs
AEGIS_RUNNER_JOB=aegis-runner
AEGIS_TASKS_SERVICE_ACCOUNT=aegis-dispatch@<project>.iam.gserviceaccount.com
AEGIS_SECRET_NAME=aegis-bundle
AEGIS_TESTBED_AGENT_URL=https://<ngrok-domain>/agent
AEGIS_PUBLIC_TESTBED_URL=https://<ngrok-domain>
AEGIS_ALLOWED_ORIGINS=https://aegis-ai-sre-platform.vercel.app
AEGIS_TRUSTED_PROXY_HOPS=2
AEGIS_DAILY_DEMO_CAP=20
AEGIS_DAILY_MODEL_CALL_CAP=400
AEGIS_RUN_MODEL_CALL_BUDGET=60
```

`aegis-bundle` JSON: `{"AEGIS_DATABASE_URL": "...", "AEGIS_SIGNING_KEYS": "k1:...", "GEMINI_API_KEY": "..."}`.
The same `AEGIS_SIGNING_KEYS` value goes in the laptop `.env`. Rotation is in
[SETUP.md](SETUP.md#rotating-the-signing-secret).

The API fails closed at boot in GCP mode without the queue settings or with
`AEGIS_TRUSTED_PROXY_HOPS` below 1.

## IAM

| Service account | Roles |
|---|---|
| `aegis-api` (API runtime) | `roles/cloudtasks.enqueuer` on the queue, `roles/iam.serviceAccountUser` on `aegis-dispatch`, `roles/secretmanager.secretAccessor` on `aegis-bundle` |
| `aegis-dispatch` (OAuth identity in each task) | `roles/run.developer` scoped to job `aegis-runner` (needs `run.jobs.runWithOverrides`) |
| `aegis-runner` (job runtime) | `roles/secretmanager.secretAccessor` on `aegis-bundle` |
| GitHub Actions deployer (OIDC, Workload Identity Federation) | `roles/run.admin` on the two resources, `roles/iam.serviceAccountUser` on the runtime accounts. No JSON keys |

## Security to finish in the deploy phase

* **Origin access.** The rate limiter trusts `AEGIS_TRUSTED_PROXY_HOPS` entries
  of `X-Forwarded-For`. Make the Cloud Run origin unreachable except through the
  Vercel proxy: restrict ingress behind a load balancer, or add a Next.js
  middleware that sets an `X-Aegis-Edge` secret header on the `/api` rewrite and
  have the API reject requests without it (constant-time compare) before it
  trusts any hop.
* The testbed agent accepts only signed requests; the ngrok endpoint exposes
  only the proxy, whose `/agent` route forwards to it.
* The vendored demo apps are unmodified upstream code with known demo-grade
  weaknesses (unsigned session cookies, verbose errors). They hold only fake
  data and run on isolated networks; do not put real data in them.

## ngrok

Free plan (checked 2026-12-23): one dev domain, 3 endpoints, 1 GB transfer and
20,000 requests a month. Free domains show an interstitial to browser GETs;
Aegis' server calls send `ngrok-skip-browser-warning`. For visitors, the least
confusing option is to serve `/app` and `/results` through the Vercel site as
external rewrites from a Next.js middleware that adds the skip header, so
visitors never see ngrok (Vercel external rewrites time out at 120 s, fine for
page loads). Until then the UI tells them to click **Visit Site** once.

## Neon

Free plan: scales to zero after 5 minutes idle (cannot be disabled), 100
CU-hours per project per month, storage limits per branch. Aegis keeps only
bounded tables (events and samples per run), so storage stays small.

## Checking that idle cost is zero

With the laptop off and nobody visiting:

1. Cloud Run `aegis-api` shows 0 instances (min instances 0) and no requests.
2. No Cloud Run Job executions (`gcloud run jobs executions list --job aegis-runner`).
3. Cloud Tasks queue `aegis-jobs` is empty.
4. Neon shows the compute as idle (suspended).
5. Billing reports for the project show no SKU usage after the last visit.
6. Vercel Hobby usage stays inside the free allowance.

There is no heartbeat: the API checks testbed health only when a visitor loads
a page, and caches it for 20 s.

## Cloud Run free tier (checked 2026-12-23)

Request-based services: 2 million requests, 180,000 vCPU-seconds and 360,000
GiB-seconds a month. Jobs: 240,000 vCPU-seconds and 450,000 GiB-seconds,
billed per instance lifetime with a one-minute minimum. A demo run (a few
minutes of one job) is far inside both.
