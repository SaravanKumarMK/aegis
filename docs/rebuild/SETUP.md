# Running Aegis locally

Everything runs on one Windows machine with Docker Desktop. The cloud half
(API, runner, database) runs in Compose with the same code it will run on GCP;
`AEGIS_RUNTIME=local` picks the local adapters.

## Requirements

* Windows 10 or 11 with Docker Desktop (WSL 2 backend), at least 6 GB of memory
  for Docker. Online Boutique needs about 2 GB on its own, see
  [testbeds/MEASUREMENTS.md](../../testbeds/MEASUREMENTS.md).
* A Gemini API key from Google AI Studio (free tier). Without it the breaker
  still works (random mutation operators) but the agents report that the model
  is unavailable and the run ends honestly as failed.
* Optional: ngrok, for letting other people reach the demo apps.

## First start

```bat
start-aegis.bat
```

The script:

1. checks that Docker Desktop is running;
2. creates `.env` from `.env.example` if missing;
3. generates `AEGIS_SIGNING_KEYS` (48 random bytes) and `POSTGRES_PASSWORD` when
   they are empty, and never overwrites existing values;
4. runs `docker compose up -d --build` (the first build takes several minutes:
   it builds the API, runner, testbed agent, proxy and web images);
5. waits for the API, starts ngrok when `NGROK_DOMAIN` is set, and prints the URLs.

Then open http://localhost:3300.

| Service | URL | Notes |
|---|---|---|
| Web | http://localhost:3300 | The five screens |
| API | http://localhost:8300/api/status | Public API, rate limited |
| Proxy | http://localhost:8090/app/ | The running demo app; `/results/` for the voting results page; `/agent/` signed testbed agent only |
| Postgres | 127.0.0.1:55433 | Loopback only, user `aegis`, password in `.env` |

The runner and the testbed agent publish no ports. Every port can be moved with
`AEGIS_WEB_PORT`, `AEGIS_API_PORT`, `AEGIS_PROXY_PORT`, `AEGIS_PG_PORT`.

## Environment

Set in `.env` (see `.env.example` for every variable):

| Variable | Meaning |
|---|---|
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | Model key. Never logged |
| `AEGIS_GEMINI_MODEL`, `AEGIS_GEMINI_FALLBACK_MODEL` | `gemini-3.5-flash-lite`, `gemini-4-hydrogen` |
| `AEGIS_SIGNING_KEYS` | `kid:secret[,kid:secret]`, first signs, all verify |
| `POSTGRES_PASSWORD` | Local database password |
| `AEGIS_DAILY_DEMO_CAP`, `AEGIS_DAILY_MODEL_CALL_CAP`, `AEGIS_RUN_MODEL_CALL_BUDGET` | Cost caps, defaults 20, 400, 60 |
| `AEGIS_SESSION_IDLE_S` | Inactivity before a demo resets, default 900 |
| `AEGIS_MAX_FIX_ATTEMPTS` | Fix attempts before an honest failure, default 3 |
| `NGROK_DOMAIN` | Your ngrok domain, optional |

## Rotating the signing secret

1. Add a new key second: `AEGIS_SIGNING_KEYS=k1:old...,k2:new...`, then
   `docker compose up -d` (every service now accepts both).
2. Move it first: `AEGIS_SIGNING_KEYS=k2:new...,k1:old...`, restart (now signing with k2).
3. Remove the old key, restart.

Secrets must be at least 32 bytes. In the cloud the same value lives in the
bundled Secret Manager secret, rotated the same way.

## Stop

```bat
stop-aegis.bat
```

Stops the Aegis services, any running testbed and ngrok. Data stays in the
`aegis-pg` volume. `docker compose down -v` deletes it.

## ngrok (optional)

ngrok's free plan gives one dev domain, 1 GB of transfer and 20,000 requests a
month. Browser visits to a free domain show a one-time ngrok notice page; API
calls from Aegis skip it with the `ngrok-skip-browser-warning` header. Put the
domain in `NGROK_DOMAIN` and `AEGIS_PUBLIC_TESTBED_URL=https://<domain>` so the
"Open the app" links point at it, then rerun `start-aegis.bat`. Visitors who
open the app see the notice once and click **Visit Site**.

## Tests

```bash
cd backend
.venv/Scripts/python.exe -m pytest tests -q -m "not docker"   # unit + integration
.venv/Scripts/python.exe -m pytest tests -q -m docker         # real Docker, slow
cd ../frontend && npm run test && npm run build
```

Integration tests read a Postgres URL from `AEGIS_IT_DATABASE_URL` and skip
when it cannot be reached. They drop and recreate the `public` schema, so point
them only at a throwaway database, never the one compose runs.
A throwaway database that stays inside the `aegis` group in Docker (the tests
default to port 55499):

```bash
docker run -d --rm --name aegis-it-pg --label com.docker.compose.project=aegis \
  --label com.docker.compose.service=it-postgres -e POSTGRES_PASSWORD=test \
  -p 127.0.0.1:55499:5432 pgvector/pgvector:pg16
docker rm -f aegis-it-pg   # when done
```

Docker shows Aegis as exactly two groups, `aegis` and `aegis-testbed`. Anything
else Aegis-related in Docker is a leftover and can be removed.

## Evaluation

```bash
backend/.venv/Scripts/python.exe eval/run_eval.py --testbed voting --runs 10 --api http://localhost:8300
```

Results go to `eval/results/<testbed>.jsonl`; [EVAL.md](EVAL.md) summarises them.
