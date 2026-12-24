'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';

import { GroupedBars } from '@/components/LazyCharts';
import { StageBars } from '@/components/StageBars';
import { Term } from '@/components/Term';
import { apiGet } from '@/lib/api';
import { duration, humanise, percent, when } from '@/lib/format';
import { statusWord } from '@/lib/strip';
import {
  EMPTY_ALL,
  faultTakeaway,
  fixRateTakeaway,
  recentTakeaway,
  speedTakeaway,
  stageLabel,
  stageTakeaway,
  testbedName,
  testbedTakeaway,
} from '@/lib/takeaways';
import type { Analytics } from '@/lib/types';

export function AnalyticsPage() {
  const q = useQuery({ queryKey: ['analytics'], queryFn: () => apiGet<Analytics>('/analytics'), refetchInterval: 30_000 });
  // A failed refetch keeps the numbers already shown.
  if (q.isLoadingError)
    return (
      <Frame>
        <p className="text-muted">Analytics could not be loaded because Aegis did not answer. This page retries every 30 seconds.</p>
      </Frame>
    );
  if (!q.data) return <Frame><div aria-busy="true" className="min-h-[24rem]" /></Frame>;
  return <AnalyticsView data={q.data} />;
}

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">How the agents are doing</h1>
      <p className="mb-8 mt-3 max-w-2xl text-lg text-muted">Every number comes from recorded demo runs. Nothing here is a sample or an estimate.</p>
      {children}
    </div>
  );
}

function Block({ title, takeaway, empty, children }: { title: string; takeaway: string | null; empty: string; children: React.ReactNode }) {
  return (
    <section className="panel p-5" aria-label={title}>
      <h2 className="text-xl">{title}</h2>
      <p className="mb-4 mt-1 text-muted">{takeaway ?? empty}</p>
      {takeaway && children}
    </section>
  );
}

export function AnalyticsView({ data }: { data: Analytics }) {
  const t = data.totals;
  if (!t.runs) {
    return (
      <Frame>
        <div className="panel p-8">
          <p className="text-lg font-medium">{EMPTY_ALL}</p>
          <Link href="/demo" className="btn btn-primary mt-6">
            Go to the demo
          </Link>
        </div>
      </Frame>
    );
  }

  const fixRate = fixRateTakeaway(data);
  const speed = speedTakeaway(data);
  return (
    <Frame>
      <div className="grid gap-4 sm:grid-cols-3">
        <Stat label="Fix success rate" value={percent(t.fix_rate ?? t.fixed / t.runs)} note={fixRate} />
        <Stat label={<Term name="mttd">Time to detect</Term>} value={duration(t.mttd_s)} note="Average from the break to the first alarm" />
        <Stat label={<Term name="mttr">Time to fix</Term>} value={duration(t.mttr_s)} note={speed} />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Block title="Faults planted and fixed" takeaway={faultTakeaway(data)} empty="No faults have been recorded yet">
          <GroupedBars
            data={data.by_fault}
            xKey="fault_type"
            xFormat={humanise}
            bars={[
              { key: 'broken', label: 'Planted', colour: 'var(--broken)' },
              { key: 'fixed', label: 'Fixed', colour: 'var(--healthy)' },
            ]}
          />
          <NumbersTable
            head={['Fault', 'Planted', 'Fixed']}
            rows={data.by_fault.map((r) => [humanise(r.fault_type), r.broken, r.fixed])}
          />
        </Block>
        <Block title="Results per app" takeaway={testbedTakeaway(data)} empty="No app has been run yet">
          <GroupedBars
            data={data.by_testbed}
            xKey="testbed_id"
            xFormat={testbedName}
            bars={[
              { key: 'runs', label: 'Runs', colour: 'var(--muted)' },
              { key: 'fixed', label: 'Fixed', colour: 'var(--healthy)' },
            ]}
          />
          <NumbersTable
            head={['App', 'Runs', 'Fixed']}
            rows={data.by_testbed.map((r) => [testbedName(r.testbed_id), r.runs, r.fixed])}
          />
        </Block>
      </div>

      <div className="mt-4">
        <Block title="Average time per stage" takeaway={stageTakeaway(data)} empty="No stage has finished yet, so there are no timings">
          <StageBars rows={data.stage_durations.map((s) => ({ label: stageLabel(s.stage), seconds: s.mean_s }))} />
        </Block>
      </div>

      <div className="mt-4">
        <Block title="Recent runs" takeaway={recentTakeaway(data)} empty="No runs have finished yet">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[36rem] text-left text-sm">
              <thead className="text-muted">
                <tr>
                  <th className="py-2 pr-4 font-medium">Started</th>
                  <th className="py-2 pr-4 font-medium">Result</th>
                  <th className="py-2 pr-4 font-medium">Took</th>
                  <th className="py-2 pr-4 font-medium">Agent steps</th>
                  <th className="py-2 pr-4 font-medium">Model calls</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--soft)]">
                {data.recent.map((r) => (
                  <tr key={r.id}>
                    <td className="py-2 pr-4">
                      <Link href={`/report/${r.id}`} className="link">
                        {when(r.created_at)}
                      </Link>
                    </td>
                    <td className="py-2 pr-4">{statusWord(r.status)}</td>
                    <td className="py-2 pr-4 tabular-nums">{duration(r.duration_s)}</td>
                    <td className="py-2 pr-4 tabular-nums">{r.steps}</td>
                    <td className="py-2 pr-4 tabular-nums">{r.model_calls}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Block>
      </div>
    </Frame>
  );
}

function Stat({ label, value, note }: { label: React.ReactNode; value: string; note: string | null }) {
  return (
    <div className="panel p-5">
      <p className="text-sm text-muted">{label}</p>
      <p className="mt-1 font-[family-name:var(--font-display)] text-4xl font-semibold tracking-tight tabular-nums">{value}</p>
      {note && <p className="mt-2 text-sm text-muted">{note}</p>}
    </div>
  );
}

function NumbersTable({ head, rows }: { head: string[]; rows: (string | number)[][] }) {
  return (
    <details className="mt-3">
      <summary className="cursor-pointer text-sm font-medium">Show the numbers</summary>
      <table className="mt-2 w-full text-left text-sm">
        <thead className="text-muted">
          <tr>{head.map((h) => <th key={h} className="py-1 pr-4 font-medium">{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={String(r[0])}>{r.map((c, i) => <td key={i} className="py-1 pr-4 tabular-nums">{c}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
