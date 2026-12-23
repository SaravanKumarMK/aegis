// A tiny stand-in for the Aegis API (docs/rebuild/API.md), for frontend work
// without the backend. Plain Node, no dependencies.
//
//   node scripts/mock-api.mjs                 normal: start, break, approve all work
//   MOCK_MODE=offline node scripts/mock-api.mjs   demo services off
//   MOCK_MODE=busy node scripts/mock-api.mjs      another visitor holds the demo
//
// shortcut: state lives in memory and the run follows a fixed script; it is a
// UI fixture, not a simulator. Replace with the real API for end-to-end tests.
import { createServer } from 'node:http';

const PORT = Number(process.env.PORT || 8000);
const MODE = process.env.MOCK_MODE || 'online';
const now = () => Date.now() / 1000;
const iso = (t) => new Date(t * 1000).toISOString();

const TESTBEDS = [
  {
    id: 'voting',
    name: 'Voting app',
    summary: 'Vote for cats or dogs and watch the tally update live.',
    services: [
      { name: 'vote', language: 'Python', breakable: true },
      { name: 'redis', language: 'Redis', breakable: false },
      { name: 'worker', language: '.NET', breakable: true },
      { name: 'db', language: 'Postgres', breakable: false },
      { name: 'result', language: 'Node.js', breakable: true },
    ],
    approx_memory_mb: 600,
    approx_start_s: 40,
  },
  {
    id: 'boutique',
    name: 'Online Boutique',
    summary: 'A small online shop: browse products, fill a cart and check out.',
    services: [
      ['frontend', 'Go'], ['cartservice', 'C#'], ['productcatalogservice', 'Go'], ['currencyservice', 'Node.js'],
      ['paymentservice', 'Node.js'], ['shippingservice', 'Go'], ['emailservice', 'Python'], ['checkoutservice', 'Go'],
      ['recommendationservice', 'Python'], ['adservice', 'Java'], ['redis-cart', 'Redis'],
    ].map(([name, language]) => ({ name, language, breakable: language !== 'Redis' })),
    approx_memory_mb: 2400,
    approx_start_s: 150,
  },
];

const PROBE = (ok, at) => ({
  ok,
  at,
  steps: [
    { name: 'Open the voting page', ok: true, status: 200, latency_ms: 38.2, detail: '' },
    { name: 'Cast a vote', ok: true, status: 200, latency_ms: 41.0, detail: '' },
    { name: 'See the vote in the results', ok, status: 200, latency_ms: ok ? 52.4 : 3010.0, detail: ok ? '' : 'The tally did not change within 3 s' },
  ],
});

const DIFF = `--- a/worker/Program.cs
+++ b/worker/Program.cs
@@ -42,7 +42,7 @@ namespace Worker
                 var redis = OpenRedisConnection(redisHost).GetDatabase();
-                string json = redis.ListLeftPopAsync("vote").Result;
+                string json = redis.ListLeftPopAsync("votes").Result;
                 if (json != null)
`;
const FIX = DIFF.replace('-                string json = redis.ListLeftPopAsync("vote").Result;\n+                string json = redis.ListLeftPopAsync("votes").Result;', '-                string json = redis.ListLeftPopAsync("votes").Result;\n+                string json = redis.ListLeftPopAsync("vote").Result;');

// The scripted run: [delay s, agent, kind, title, message, status after]
const SCRIPT = [
  [1, 'breaker', 'step', 'Planting a bug', 'A random change is being made somewhere in the source', 'breaking'],
  [3, 'breaker', 'result', 'The app is broken', 'The break was verified: the app builds but a user journey fails', 'broken'],
  [2, 'detect', 'step', 'Using the app', 'Cast a vote, then checked the results page', 'detecting'],
  [2, 'detect', 'result', 'A check failed', 'Votes are not showing up in the results', 'investigating'],
  [2, 'investigate', 'tool', 'Reading worker logs', 'Looking at the last 200 lines from the worker', 'investigating'],
  [2, 'investigate', 'model_wait', 'model_wait', 'The model is busy. Trying again in 6 s', 'investigating'],
  [3, 'investigate', 'thought', 'The worker is idle', 'It starts cleanly but never logs a processed vote, so it may be reading the wrong place', 'diagnosing'],
  [3, 'diagnose', 'result', 'Root cause found', 'The worker pops votes from a queue named "votes" but the vote service pushes to "vote"', 'fixing'],
  [3, 'fix', 'step', 'Writing a fix', 'Changing the queue name in worker/Program.cs', 'testing'],
  [3, 'test', 'step', 'Testing in a safe copy', 'Built the worker and cast a vote end to end', 'testing'],
  [2, 'test', 'result', 'The fix works in the copy', 'The vote now appears in the results', 'awaiting_approval'],
];
const AFTER_APPROVE = [
  [2, 'apply', 'step', 'Applying the fix', 'Rebuilding the worker with the change', 'applying'],
  [3, 'verify', 'step', 'Checking the real app', 'Cast a vote and watched the results page', 'verifying'],
  [2, 'verify', 'result', 'The app works again', 'Every check passed', 'fixed'],
];

const STRIP = {
  breaking: 'broken', broken: 'broken', detecting: 'investigating', investigating: 'investigating',
  diagnosing: 'investigating', fixing: 'fixing', testing: 'fixing', awaiting_approval: 'awaiting_approval',
  applying: 'fixing', verifying: 'fixing', fixed: 'fixed', failed: 'failed', rejected: 'failed', cancelled: 'idle',
};
const TERMINAL = new Set(['fixed', 'failed', 'rejected', 'cancelled']);

let seq = 0;
const runs = new Map();
const state = { testbed: null, startedAt: 0, token: null, activeRun: null };

function makeRun(id, testbed, createdAt, status) {
  return { id, testbed_id: testbed, status, attempt: 1, created_at: createdAt, ended_at: null, model_calls: 0, events: [], queue: [], nextAt: 0 };
}

// One finished run so Report, Analytics and Logs have something to show.
const past = makeRun('run_past1', 'voting', now() - 3600, 'fixed');
past.ended_at = now() - 3300;
past.model_calls = 14;
for (const [, agent, kind, title, message] of [...SCRIPT, ...AFTER_APPROVE]) past.events.push(ev(past, agent, kind, title, message, now() - 3500));
runs.set(past.id, past);

function ev(run, agent, kind, title, message, at = now()) {
  seq += 1;
  const e = { id: seq, run_id: run.id, seq: run.events.length + 1, at: iso(at), agent, kind, title, message, detail: { mock: true } };
  return e;
}

function advance() {
  for (const run of runs.values()) {
    while (run.queue.length && now() >= run.nextAt) {
      const [, agent, kind, title, message, status] = run.queue.shift();
      run.events.push(ev(run, agent, kind, title, message));
      run.status = status;
      if (kind === 'model_wait' || kind === 'thought' || kind === 'result') run.model_calls += 1;
      if (TERMINAL.has(status)) run.ended_at = now();
      if (run.queue.length) run.nextAt = now() + run.queue[0][0];
    }
  }
}

function schedule(run, steps) {
  run.queue.push(...steps);
  run.nextAt = now() + steps[0][0];
}

const reached = (run, s) => [...SCRIPT, ...AFTER_APPROVE].findIndex((x) => x[5] === s) <= [...SCRIPT, ...AFTER_APPROVE].findIndex((x) => x[5] === run.status) || run.status === 'fixed';

function detail(run) {
  const t0 = typeof run.created_at === 'number' ? run.created_at : now();
  const diag = reached(run, 'fixing')
    ? {
        root_cause: 'The worker reads votes from the wrong queue',
        service: 'worker',
        file: 'worker/Program.cs',
        explanation: 'The vote service puts each vote in a queue called "vote". The worker looks in a queue called "votes", finds nothing, and the results never change.',
        confidence: 'high',
        evidence: [
          { id: 'ev_1', summary: 'The worker has logged no processed votes in 5 minutes', source: 'logs:worker' },
          { id: 'ev_2', summary: 'The queue "vote" holds 12 waiting items', source: 'metrics:redis' },
          { id: 'ev_3', summary: 'worker/Program.cs line 43 reads from "votes"', source: 'code:worker/Program.cs' },
        ],
      }
    : null;
  const haveTest = reached(run, 'awaiting_approval');
  const fixed = run.status === 'fixed';
  return {
    id: run.id, testbed_id: run.testbed_id, status: run.status, strip: STRIP[run.status], attempt: run.attempt,
    outcome: TERMINAL.has(run.status) ? run.status : null, created_at: iso(t0), ended_at: run.ended_at ? iso(run.ended_at) : null,
    duration_s: (run.ended_at ?? now()) - t0, model_calls: run.model_calls,
    headline: diag ? 'Votes are not reaching the database' : null,
    stages: [
      ['detect', 'Detect', 12], ['investigate', 'Investigate', 64], ['diagnose', 'Diagnose', 21], ['fix', 'Fix', 35],
      ['test', 'Test', 48], ['approve', 'Approve', 30], ['apply', 'Apply', 40], ['verify', 'Verify', 14],
    ].slice(0, fixed ? 8 : haveTest ? 5 : 0).map(([name, label, d]) => ({ name, label, started_at: iso(t0), ended_at: iso(t0 + d), duration_s: d })),
    diagnosis: diag,
    patch: diag ? { summary: 'Read votes from the same queue the vote service writes to', diff: FIX, files: ['worker/Program.cs'] } : null,
    test_result: haveTest
      ? { ok: true, build_ok: true, probe_before: PROBE(false, t0 + 20), probe_after: PROBE(true, t0 + 150), reproduced: true,
          tests: [{ name: 'Reproduce: a vote reaches the results', ok: true, detail: 'Failed before the fix, passes after' }, { name: 'Worker builds', ok: true, detail: '' }] }
      : null,
    verification: fixed ? { ok: true, probe_after: PROBE(true, (run.ended_at ?? now()) - 5), rolled_back: false } : null,
    error: null,
    app_url: 'http://localhost:8090/app/',
  };
}

function summary(run) {
  const d = detail(run);
  return { id: d.id, testbed_id: d.testbed_id, status: d.status, strip: d.strip, attempt: d.attempt, outcome: d.outcome, created_at: d.created_at, ended_at: d.ended_at, duration_s: d.duration_s, model_calls: d.model_calls, headline: d.headline };
}

function status(req) {
  if (MODE === 'offline') {
    return { services_online: false, offline_message: 'Aegis works only while its demo services are turned on. They are off right now.', llm_configured: true, strip: 'idle', testbeds: TESTBEDS, testbed: null, session: { held: false, mine: false, seconds_left: 0 }, active_run_id: null, caps: { demos_left_today: 17, model_calls_left_today: 320 } };
  }
  const mine = !!state.token && req.headers['x-aegis-session'] === state.token;
  let testbed = null;
  if (state.testbed || MODE === 'busy') {
    const id = state.testbed ?? 'voting';
    const elapsed = MODE === 'busy' ? 99 : now() - state.startedAt;
    const names = TESTBEDS.find((t) => t.id === id).services.map((s) => s.name);
    const steps = ['Copying clean source', ...names.map((n) => `Building ${n}`), 'Starting services', 'Checking the app works'];
    const done = Math.floor(elapsed / 1.2);
    const run = state.activeRun && runs.get(state.activeRun);
    const broken = run && !TERMINAL.has(run.status) && reached(run, 'broken');
    testbed = {
      active: id,
      phase: done >= steps.length ? 'running' : 'starting',
      progress: steps.map((step, i) => ({ step, status: i < done ? 'done' : i === done ? 'running' : 'pending', detail: '', at: state.startedAt + i * 1.2 })),
      services: names.map((name) => ({ name, state: 'running', health: broken && name === 'worker' ? 'unhealthy' : 'healthy', restarts: 0 })),
      app_url: 'http://localhost:8090/app/',
      results_url: id === 'voting' ? 'http://localhost:8090/results/' : null,
    };
  }
  const run = state.activeRun && runs.get(state.activeRun);
  return {
    services_online: true, offline_message: null, llm_configured: true,
    strip: run ? STRIP[run.status] : testbed?.phase === 'running' ? 'healthy' : 'idle',
    testbeds: TESTBEDS, testbed,
    session: MODE === 'busy' ? { held: true, mine: false, seconds_left: 312 } : { held: !!state.token, mine, seconds_left: state.token ? 840 : 0 },
    active_run_id: run ? run.id : null,
    caps: { demos_left_today: 17, model_calls_left_today: 320 },
  };
}

function analytics() {
  const all = [...runs.values()];
  const fixed = all.filter((r) => r.status === 'fixed').length;
  return {
    totals: { runs: all.length, fixed, failed: all.filter((r) => r.status === 'failed').length, rejected: all.filter((r) => r.status === 'rejected').length, fix_rate: all.length ? fixed / all.length : null, mttd_s: 21.5, mttr_s: 410.2 },
    by_testbed: TESTBEDS.map((t) => ({ testbed_id: t.id, runs: all.filter((r) => r.testbed_id === t.id).length, fixed: all.filter((r) => r.testbed_id === t.id && r.status === 'fixed').length })).filter((r) => r.runs),
    by_fault: [{ fault_type: 'wrong_env_name', broken: all.length, fixed }],
    stage_durations: [['detect', 12], ['investigate', 64], ['diagnose', 21], ['fix', 35], ['test', 48], ['apply', 40], ['verify', 14]].map(([stage, mean_s]) => ({ stage, mean_s })),
    recent: all.map((r) => ({ id: r.id, created_at: iso(r.created_at), status: r.status, duration_s: (r.ended_at ?? now()) - r.created_at, model_calls: r.model_calls, steps: r.events.length })),
  };
}

function samples(run) {
  const t0 = run.created_at;
  const end = run.ended_at ?? now();
  const out = [];
  for (let t = t0 - 30; t <= end; t += 5) {
    const broken = t >= t0 + 4 && (run.status !== 'fixed' || t < end - 10);
    out.push({ at: t, ok: !broken, latency_ms: broken ? 2900 + Math.random() * 200 : 40 + Math.random() * 15, failed: broken ? ['See the vote in the results'] : [] });
  }
  const markers = [{ at: t0 + 4, label: 'Broken' }, { at: t0 + 12, label: 'Detected' }];
  if (run.status === 'fixed') markers.push({ at: end - 20, label: 'Approved' }, { at: end - 10, label: 'Fixed' });
  return { samples: out, markers };
}

const send = (res, code, body) => {
  res.writeHead(code, { 'Content-Type': 'application/json' });
  res.end(body === undefined ? '' : JSON.stringify(body));
};
const fail = (res, code, c, message, extra = {}) => send(res, code, { error: { code: c, message }, ...extra });

async function readBody(req) {
  let s = '';
  for await (const c of req) s += c;
  try { return s ? JSON.parse(s) : {}; } catch { return {}; }
}

createServer(async (req, res) => {
  advance();
  const url = new URL(req.url, 'http://x');
  const p = url.pathname;
  const m = req.method;
  const offline = MODE === 'offline';
  const own = () => state.token && req.headers['x-aegis-session'] === state.token;

  if (m === 'GET' && p === '/api/status') return send(res, 200, status(req));

  if (p === '/api/session' && m === 'POST') {
    if (offline) return fail(res, 503, 'OFFLINE', 'The demo services are off right now');
    if (MODE === 'busy' || (state.token && !own())) return fail(res, 409, 'BUSY', 'Someone is running a demo', { seconds_left: 312 });
    state.token ??= 'tok_' + Math.random().toString(36).slice(2);
    return send(res, 201, { token: state.token, seconds_left: 900 });
  }
  if (p === '/api/session' && m === 'DELETE') { Object.assign(state, { testbed: null, token: null, activeRun: null }); return send(res, 204); }

  if (m === 'POST' && (p.startsWith('/api/demo/') || /^\/api\/runs\/[^/]+\/(approve|reject)$/.test(p))) {
    if (offline) return fail(res, 503, 'OFFLINE', 'The demo services are off right now');
    if (!own()) return fail(res, 403, 'NOT_YOURS', 'Start a demo first, or wait for the current one to end');
    const body = await readBody(req);
    if (p === '/api/demo/start') { state.testbed = body.testbed_id === 'boutique' ? 'boutique' : 'voting'; state.startedAt = now(); return send(res, 202, { ok: true }); }
    if (p === '/api/demo/reset') { Object.assign(state, { testbed: null, activeRun: null }); return send(res, 202, { ok: true }); }
    if (p === '/api/demo/break') {
      const active = state.activeRun && runs.get(state.activeRun);
      if (active && !TERMINAL.has(active.status)) return fail(res, 409, 'RUN_ACTIVE', 'A run is already in progress');
      const run = makeRun('run_' + Date.now().toString(36), state.testbed ?? 'voting', now(), 'breaking');
      runs.set(run.id, run);
      schedule(run, SCRIPT);
      state.activeRun = run.id;
      return send(res, 202, { run_id: run.id });
    }
    const [, , , id, action] = p.split('/');
    const run = runs.get(id);
    if (!run) return fail(res, 404, 'NOT_FOUND', 'No such run');
    if (run.status !== 'awaiting_approval') return fail(res, 409, 'NOT_WAITING', 'This run is not waiting for a decision');
    if (action === 'approve') schedule(run, AFTER_APPROVE);
    else { run.events.push(ev(run, 'approve', 'result', 'Fix rejected', 'A visitor rejected the fix. Nothing was changed')); run.status = 'rejected'; run.ended_at = now(); }
    return send(res, 202, { ok: true });
  }

  if (m === 'GET' && p === '/api/runs') {
    const q = (url.searchParams.get('q') || '').toLowerCase();
    const list = [...runs.values()].reverse().map(summary)
      .filter((r) => (!url.searchParams.get('status') || r.status === url.searchParams.get('status')) && (!url.searchParams.get('testbed') || r.testbed_id === url.searchParams.get('testbed')) && (!q || JSON.stringify(r).toLowerCase().includes(q)));
    return send(res, 200, { runs: list.slice(0, Number(url.searchParams.get('limit') || 50)), next_before: null });
  }
  const rm = p.match(/^\/api\/runs\/([^/]+)(?:\/(events|samples|report))?$/);
  if (m === 'GET' && rm) {
    const run = runs.get(rm[1]);
    if (!run) return fail(res, 404, 'NOT_FOUND', 'No such run');
    if (rm[2] === 'events') {
      const after = Number(url.searchParams.get('after') || 0);
      return send(res, 200, { events: run.events.filter((e) => e.seq > after).map(({ id: _i, run_id: _r, ...e }) => e), status: run.status, strip: STRIP[run.status] });
    }
    if (rm[2] === 'samples') return send(res, 200, samples(run));
    if (rm[2] === 'report') {
      const d = detail(run);
      const done = TERMINAL.has(run.status);
      return send(res, 200, {
        ...d,
        broken: done ? { service: 'worker', file: 'worker/Program.cs', fault_type: 'wrong_env_name', description: 'Renamed the queue the worker reads from', diff: DIFF, method: 'mutation' } : null,
        found: d.diagnosis ? { service: 'worker', file: 'worker/Program.cs', root_cause: d.diagnosis.root_cause } : null,
        match: done && d.diagnosis ? { service: true, file: true } : null,
        hidden_reason: done ? null : 'The break stays hidden until the run ends',
      });
    }
    return send(res, 200, detail(run));
  }
  if (m === 'GET' && p === '/api/analytics') return send(res, 200, analytics());
  if (m === 'GET' && p === '/api/events') {
    const sp = url.searchParams;
    const q = (sp.get('q') || '').toLowerCase();
    const all = [...runs.values()].flatMap((r) => r.events).sort((a, b) => b.id - a.id)
      .filter((e) => (!sp.get('agent') || e.agent === sp.get('agent')) && (!sp.get('kind') || e.kind === sp.get('kind')) && (!sp.get('run_id') || e.run_id === sp.get('run_id')) && (!sp.get('before_id') || e.id < Number(sp.get('before_id'))) && (!q || (e.title + ' ' + e.message).toLowerCase().includes(q)));
    const limit = Number(sp.get('limit') || 100);
    const page = all.slice(0, limit);
    return send(res, 200, { events: page, next_before_id: all.length > limit ? page[page.length - 1].id : null });
  }
  if (m === 'GET' && p === '/api/testbed/probe') return state.testbed ? send(res, 200, PROBE(true, now())) : fail(res, 409, 'NO_TESTBED', 'No app is running');
  return fail(res, 404, 'NOT_FOUND', 'Unknown endpoint');
}).listen(PORT, () => console.warn(`mock Aegis API on http://localhost:${PORT} (mode: ${MODE})`));
