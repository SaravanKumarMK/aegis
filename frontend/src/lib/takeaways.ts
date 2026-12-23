// One plain-English sentence per chart, computed from the recorded data.
// Each returns null when there is nothing to say; the caller shows its empty state.
import type { Analytics, Samples } from './types';
import { duration, humanise, percent, TESTBED_NAMES } from './format';

type A = Analytics;

export const EMPTY_ALL = 'No runs yet. Break an app on the Demo screen to see results here';

const STAGE_LABELS: Record<string, string> = {
  detect: 'Detect',
  investigate: 'Investigate',
  diagnose: 'Diagnose',
  fix: 'Fix',
  test: 'Test',
  approve: 'Approve',
  apply: 'Apply',
  verify: 'Verify',
};
export const stageLabel = (s: string) => STAGE_LABELS[s] ?? humanise(s);
export const testbedName = (id: string) => TESTBED_NAMES[id] ?? humanise(id);

export function fixRateTakeaway(a: A): string | null {
  const t = a.totals;
  if (!t.runs) return null;
  const rate = t.fix_rate ?? t.fixed / t.runs;
  let s = `${t.fixed} of ${t.runs} runs ended with the app working again (${percent(rate)})`;
  if (t.rejected) s += `, and visitors rejected ${t.rejected} proposed ${t.rejected === 1 ? 'fix' : 'fixes'}`;
  return s;
}

export function speedTakeaway(a: A): string | null {
  const { mttd_s, mttr_s } = a.totals;
  if (mttd_s === null && mttr_s === null) return null;
  const parts: string[] = [];
  if (mttd_s !== null) parts.push(`spot a break in ${duration(mttd_s)}`);
  if (mttr_s !== null) parts.push(`get the app working again ${duration(mttr_s)} after it broke`);
  return `On average the agents ${parts.join(' and ')}`;
}

export function faultTakeaway(a: A): string | null {
  const rows = a.by_fault.filter((r) => r.broken > 0);
  if (!rows.length) return null;
  const top = [...rows].sort((x, y) => y.broken - x.broken)[0]!;
  const unfixed = rows.filter((r) => r.fixed < r.broken);
  if (!unfixed.length) {
    return `Every planted fault was fixed. ${humanise(top.fault_type)} was planted most often (${top.broken} times)`;
  }
  const worst = [...unfixed].sort((x, y) => x.fixed / x.broken - y.fixed / y.broken)[0]!;
  return `${humanise(worst.fault_type)} faults are the hardest so far: ${worst.fixed} of ${worst.broken} fixed`;
}

export function testbedTakeaway(a: A): string | null {
  const rows = a.by_testbed.filter((r) => r.runs > 0);
  if (!rows.length) return null;
  if (rows.length === 1) {
    const r = rows[0]!;
    return `All runs so far used the ${testbedName(r.testbed_id)}, and ${r.fixed} of ${r.runs} were fixed`;
  }
  const best = [...rows].sort((x, y) => y.fixed / y.runs - x.fixed / x.runs)[0]!;
  return `The ${testbedName(best.testbed_id)} has the best record: ${best.fixed} of ${best.runs} runs fixed`;
}

export function stageTakeaway(a: A): string | null {
  const rows = a.stage_durations.filter((r) => r.mean_s > 0);
  if (!rows.length) return null;
  const slow = [...rows].sort((x, y) => y.mean_s - x.mean_s)[0]!;
  const total = rows.reduce((n, r) => n + r.mean_s, 0);
  return `${stageLabel(slow.stage)} takes the longest, about ${duration(slow.mean_s)} or ${percent(slow.mean_s / total)} of a run`;
}

export function recentTakeaway(a: A): string | null {
  if (!a.recent.length) return null;
  const fixed = a.recent.filter((r) => r.status === 'fixed').length;
  return `Of the last ${a.recent.length} ${a.recent.length === 1 ? 'run' : 'runs'}, ${fixed} ended fixed`;
}

/** Share of failed checks over the last few samples, so one blip does not read as an outage. */
export function rollingErrorRate(samples: Samples['samples'], window = 5) {
  return samples.map((s, i) => {
    const slice = samples.slice(Math.max(0, i - window + 1), i + 1);
    const failed = slice.filter((x) => !x.ok).length;
    return { at: s.at, error_pct: Math.round((failed / slice.length) * 100), latency_ms: s.latency_ms };
  });
}

export function samplesTakeaway(data: Samples): string | null {
  if (!data.samples.length) return null;
  const rows = rollingErrorRate(data.samples);
  const at = (label: string) => data.markers.find((m) => m.label === label)?.at;
  const broke = at('Broken') ?? rows[0]!.at;
  const fixed = at('Fixed');
  const during = rows.filter((r) => r.at >= broke && (fixed === undefined || r.at <= fixed));
  const peak = Math.max(0, ...during.map((r) => r.error_pct));
  const end = rows[rows.length - 1]!.error_pct;
  if (fixed === undefined) return `Errors peaked at ${peak}% after the break and are at ${end}% now`;
  return `Errors peaked at ${peak}% after the break and were at ${end}% at the end, after the fix`;
}
