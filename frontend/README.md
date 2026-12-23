# Aegis web

The visitor-facing site for the Aegis live demo: Next.js 15 (App Router), React 19,
TypeScript, Tailwind 4, TanStack Query, Recharts. No login.

## Screens

| Route | What it is |
|---|---|
| `/` | Minimal landing page, no client data fetching |
| `/demo` | Pick an app, start it, open it, break it, reset |
| `/live`, `/live/[id]` | The agents' timeline in plain English; approve or reject the fix |
| `/report/[id]` | What broke vs what was found, root cause, fix, probes before and after, chart |
| `/analytics` | Fix rate, time to detect and fix, faults, per app, stage durations, recent runs |
| `/logs` | All runs and agent steps, searchable and filterable, raw JSON on demand |

Every platform screen has the status strip and the offline and busy banners.

## Running locally

```bash
npm ci
npm run dev                       # proxies /api to http://localhost:8300
AEGIS_API_URL=http://localhost:8010 npm run dev   # or any other API
```

Without the backend, use the mock API (plain Node, follows `docs/rebuild/API.md`):

```bash
npm run mock-api                          # normal: start, break, approve all work
MOCK_MODE=offline npm run mock-api        # demo services off
MOCK_MODE=busy npm run mock-api           # another visitor holds the demo
PORT=8010 npm run mock-api                # if 8000 is taken
```

## Data

The browser calls only same-origin `/api/*`. `next.config.mjs` rewrites it to
`${AEGIS_API_URL}/api/*` (default `http://localhost:8300`), so there is no CORS and no
API origin in the bundle. The value is read when the config loads, which on Vercel is
build time: set `AEGIS_API_URL` in the project settings and redeploy after changing it.

`/api/status` is polled every 3 s and run events every 1.5 s. Polling pauses while the
tab is hidden and backs off on errors. The session token lives in `sessionStorage` and
is sent as `X-Aegis-Session`; a session is requested lazily on the first Start.

## Checks

```bash
npm run lint && npm run typecheck && npm run test && npm run build
```

The build enforces lint and types. `src/copy-rules.test.ts` fails on em dashes and on
headings that end in a full stop or use interpuncts.

## Notes

- The repository root `.gitignore` ignores every `logs/` folder. `frontend/.gitignore`
  re-includes the `/logs` route and `globals.css` adds it as a Tailwind `@source`;
  keep both or the Logs screen silently disappears from git and loses its styles.
- Recharts is loaded only on Report and Analytics, through `components/LazyCharts.tsx`.
- `Dockerfile` builds a standalone image (`BUILD_STANDALONE=1`); Vercel ignores it and
  uses `vercel.json`.
