import type { Analytics, RunDetail, RunEvent, Status } from '@/lib/types';

export function status(over: Partial<Status> = {}): Status {
  return {
    services_online: true,
    offline_message: null,
    llm_configured: true,
    strip: 'idle',
    testbeds: [
      {
        id: 'voting',
        name: 'Voting app',
        summary: 'Vote for cats or dogs and see the tally update.',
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
    ],
    testbed: null,
    session: { held: false, mine: false, seconds_left: 0 },
    active_run_id: null,
    caps: { demos_left_today: 10, model_calls_left_today: 300 },
    ...over,
  };
}

export function run(over: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 'run_1',
    testbed_id: 'voting',
    status: 'awaiting_approval',
    strip: 'awaiting_approval',
    attempt: 1,
    outcome: null,
    created_at: '2026-12-23T10:00:00Z',
    ended_at: null,
    duration_s: 120,
    model_calls: 9,
    headline: 'Votes are not reaching the database',
    stages: [],
    diagnosis: {
      root_cause: 'The worker reads the wrong queue name',
      service: 'worker',
      file: 'worker/Program.cs',
      explanation: 'Votes wait in a queue the worker never reads.',
      confidence: 'high',
      evidence: [{ id: 'ev_1', summary: 'Worker logs show no votes processed', source: 'logs:worker' }],
    },
    patch: { summary: 'Use the right queue name', diff: '--- a/x\n+++ b/x\n-bad\n+good\n', files: ['worker/Program.cs'] },
    test_result: null,
    verification: null,
    error: null,
    app_url: 'http://localhost:8090/app/',
    ...over,
  };
}

export function event(seq: number, over: Partial<RunEvent> = {}): RunEvent {
  return { seq, at: '2026-12-23T10:00:00Z', agent: 'detect', kind: 'step', title: 'Step ' + seq, message: '', detail: {}, ...over };
}

export function analytics(over: Partial<Analytics> = {}): Analytics {
  return {
    totals: { runs: 0, fixed: 0, failed: 0, rejected: 0, fix_rate: null, mttd_s: null, mttr_s: null },
    by_testbed: [],
    by_fault: [],
    stage_durations: [],
    recent: [],
    ...over,
  };
}
