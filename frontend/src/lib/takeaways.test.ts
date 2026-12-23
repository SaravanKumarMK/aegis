import { describe, expect, it } from 'vitest';

import { analytics } from '@/test/fixtures';

import {
  faultTakeaway,
  fixRateTakeaway,
  recentTakeaway,
  samplesTakeaway,
  speedTakeaway,
  stageTakeaway,
  testbedTakeaway,
} from './takeaways';

const full = analytics({
  totals: { runs: 12, fixed: 9, failed: 2, rejected: 1, fix_rate: 0.75, mttd_s: 21.5, mttr_s: 410.2 },
  by_testbed: [
    { testbed_id: 'voting', runs: 7, fixed: 6 },
    { testbed_id: 'boutique', runs: 5, fixed: 3 },
  ],
  by_fault: [
    { fault_type: 'comparison_flip', broken: 4, fixed: 3 },
    { fault_type: 'wrong_port', broken: 3, fixed: 1 },
  ],
  stage_durations: [
    { stage: 'detect', mean_s: 18 },
    { stage: 'fix', mean_s: 162 },
  ],
  recent: [
    { id: 'a', created_at: '', status: 'fixed', duration_s: 300, model_calls: 18, steps: 31 },
    { id: 'b', created_at: '', status: 'failed', duration_s: 500, model_calls: 30, steps: 50 },
  ],
});

describe('analytics takeaways', () => {
  it('are computed from the data', () => {
    expect(fixRateTakeaway(full)).toBe('9 of 12 runs ended with the app working again (75%), and visitors rejected 1 proposed fix');
    expect(speedTakeaway(full)).toBe('On average the agents spot a break in 22 s and get the app working again 6 min 50 s after it broke');
    expect(faultTakeaway(full)).toBe('Wrong port faults are the hardest so far: 1 of 3 fixed');
    expect(testbedTakeaway(full)).toBe('The Voting app has the best record: 6 of 7 runs fixed');
    expect(stageTakeaway(full)).toBe('Fix takes the longest, about 2 min 42 s or 90% of a run');
    expect(recentTakeaway(full)).toBe('Of the last 2 runs, 1 ended fixed');
  });

  it('change when the data changes', () => {
    const allFixed = analytics({ by_fault: [{ fault_type: 'off_by_one', broken: 2, fixed: 2 }] });
    expect(faultTakeaway(allFixed)).toBe('Every planted fault was fixed. Off by one was planted most often (2 times)');
  });

  it('are null when there is nothing to say, so the empty state shows instead', () => {
    const empty = analytics();
    for (const f of [fixRateTakeaway, speedTakeaway, faultTakeaway, testbedTakeaway, stageTakeaway, recentTakeaway]) {
      expect(f(empty)).toBeNull();
    }
    expect(samplesTakeaway({ samples: [], markers: [] })).toBeNull();
  });

  it('read the error peak between the break and the fix', () => {
    const s = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13].map((i) => ({ at: i, ok: i < 2 || i > 7, latency_ms: 40, failed: [] }));
    expect(samplesTakeaway({ samples: s, markers: [{ at: 2, label: 'Broken' }, { at: 8, label: 'Fixed' }] })).toBe(
      'Errors peaked at 100% after the break and were at 0% at the end, after the fix',
    );
  });
});
