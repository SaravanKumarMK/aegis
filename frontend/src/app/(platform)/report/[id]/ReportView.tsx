'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useEffect, useRef } from 'react';

import { AppLinks } from '@/components/AppLinks';
import { Diff } from '@/components/Diff';
import { SamplesChart } from '@/components/LazyCharts';
import { ProbeTable } from '@/components/ProbeTable';
import { StageBars } from '@/components/StageBars';
import { Term } from '@/components/Term';
import { apiGet, ApiError, isNotFound } from '@/lib/api';
import { duration, humanise, TESTBED_NAMES, when } from '@/lib/format';
import { stripView } from '@/lib/strip';
import { samplesTakeaway } from '@/lib/takeaways';
import type { Report, Samples } from '@/lib/types';
import { TERMINAL } from '@/lib/types';

const OUTCOME: Record<string, string> = {
  fixed: 'The agents found the bug, you approved their fix, and the app works again',
  failed: 'The agents could not produce a fix that passed every check',
  rejected: 'A fix was proposed and rejected, so nothing in the app was changed',
  cancelled: 'The run was stopped before it finished',
};

export function ReportView({ id }: { id: string }) {
  const report = useQuery({
    queryKey: ['report', id],
    queryFn: () => apiGet<Report>(`/runs/${encodeURIComponent(id)}/report`),
    refetchInterval: (q) => ((q.state.data && TERMINAL.has(q.state.data.status)) || isNotFound(q.state.error) ? false : 5000),
    retry: 0,
  });
  const live = report.data ? !TERMINAL.has(report.data.status) : null;
  const samples = useQuery({
    queryKey: ['samples', id],
    queryFn: () => apiGet<Samples>(`/runs/${encodeURIComponent(id)}/samples`),
    refetchInterval: live ? 5000 : false,
    retry: 0,
  });
  // Samples keep arriving until the run ends, so fetch once more when it does.
  const { refetch: refetchSamples } = samples;
  const wasLive = useRef(false);
  useEffect(() => {
    if (live) wasLive.current = true;
    else if (live === false && wasLive.current) {
      wasLive.current = false;
      void refetchSamples();
    }
  }, [live, refetchSamples]);

  // A failed refetch keeps the report already shown.
  if (report.isLoadingError) {
    const missing = report.error instanceof ApiError && report.error.status === 404;
    return (
      <div>
        <h1 className="text-3xl">{missing ? 'This report does not exist' : 'The report could not be loaded'}</h1>
        <p className="mt-2 text-muted">
          {missing ? 'The run may have been cleared.' : 'Aegis did not answer. It will work again once the server is reachable.'}{' '}
          <Link href="/logs" className="link">See all runs</Link>
        </p>
      </div>
    );
  }
  const r = report.data;
  if (!r) return <div aria-busy="true" className="min-h-[30rem]"><h1 className="text-3xl">Loading the report</h1></div>;

  const terminal = TERMINAL.has(r.status);
  const view = stripView(r.strip);
  const before = r.test_result?.probe_before ?? null;
  const after = r.verification?.probe_after ?? r.test_result?.probe_after ?? null;
  const takeaway = samples.data ? samplesTakeaway(samples.data) : null;

  return (
    <article className="space-y-14">
      <header>
        <h1 className="text-3xl sm:text-5xl">{r.headline || `Run on the ${TESTBED_NAMES[r.testbed_id] ?? r.testbed_id}`}</h1>
        <p className="mt-3 max-w-3xl text-lg">
          <span className="font-semibold" style={{ color: view.tone }}>
            {view.label}.
          </span>{' '}
          <span className="text-muted">{OUTCOME[r.status] ?? 'This run is still going. The report fills in as it progresses'}</span>
        </p>
        <p className="mt-2 text-sm text-muted">
          {TESTBED_NAMES[r.testbed_id] ?? r.testbed_id}, started {when(r.created_at)}, took {duration(r.duration_s)}, {r.model_calls}{' '}
          <Term name="model">model</Term> {r.model_calls === 1 ? 'call' : 'calls'}{r.attempt > 1 ? `, ${r.attempt} attempts` : ''}
        </p>
        <div className="mt-6 flex flex-wrap items-center gap-3">
          {!terminal && (
            <Link href={`/live/${r.id}`} className="btn btn-primary">
              Watch it live
            </Link>
          )}
          {terminal && (
            <Link href="/demo" className="btn btn-primary">
              Run another demo
            </Link>
          )}
          <AppLinks appUrl={r.app_url} />
        </div>
      </header>

      <section aria-labelledby="vs-h">
        <h2 id="vs-h" className="text-2xl sm:text-3xl">What we broke and what the agents found</h2>
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <div className="panel p-5">
            <h3 className="text-lg">What we broke</h3>
            {r.broken ? (
              <>
                <p className="mt-2 font-medium">{r.broken.description}</p>
                <Facts
                  rows={[
                    ['Service', r.broken.service],
                    ['File', r.broken.file],
                    ['Kind of fault', humanise(r.broken.fault_type)],
                    ['Invented by', r.broken.method === 'llm' ? 'An AI model' : 'A random code mutation'],
                  ]}
                />
                <details className="mt-4">
                  <summary className="cursor-pointer text-sm font-medium">Show the planted change</summary>
                  <div className="mt-3">
                    <Diff diff={r.broken.diff} label="Planted change" />
                  </div>
                </details>
              </>
            ) : (
              <p className="mt-2 text-muted">{r.hidden_reason ?? 'The break stays hidden until the run ends'}</p>
            )}
          </div>
          <div className="panel p-5">
            <h3 className="text-lg">What the agents found</h3>
            {r.found ? (
              <>
                <p className="mt-2 font-medium">{r.found.root_cause}</p>
                <Facts
                  rows={[
                    ['Service', r.found.service, r.match?.service],
                    ['File', r.found.file, r.match?.file],
                  ]}
                />
              </>
            ) : (
              <p className="mt-2 text-muted">The agents did not name a cause in this run</p>
            )}
          </div>
        </div>
      </section>

      {r.diagnosis && (
        <section aria-labelledby="rc-h">
          <h2 id="rc-h" className="text-2xl sm:text-3xl">Root cause</h2>
          <p className="mt-3 max-w-3xl text-lg font-medium">{r.diagnosis.root_cause}</p>
          <p className="mt-2 max-w-3xl text-muted">{r.diagnosis.explanation}</p>
          <p className="mt-2 text-sm text-muted">
            <Term name="confidence">Confidence</Term>: {humanise(r.diagnosis.confidence)}
          </p>
          {r.diagnosis.evidence.length > 0 && (
            <ul className="mt-4 max-w-3xl space-y-2">
              {r.diagnosis.evidence.map((e) => (
                <li key={e.id} className="rounded-lg border border-[var(--line)] bg-[var(--panel)] px-3 py-2 text-sm">
                  {e.summary}
                  <span className="block text-xs text-muted">From {e.source.replace(':', ', ')}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {r.patch && (
        <section aria-labelledby="fix-h">
          <h2 id="fix-h" className="text-2xl sm:text-3xl">The fix</h2>
          <p className="mb-4 mt-2 max-w-3xl text-muted">{r.patch.summary}</p>
          <Diff diff={r.patch.diff} label="Fix code change" />
        </section>
      )}

      <section aria-labelledby="proof-h">
        <h2 id="proof-h" className="text-2xl sm:text-3xl">Proof it works</h2>
        <p className="mt-2 max-w-3xl text-muted">
          A <Term name="probe">probe</Term> uses the app like a visitor. It ran with the bug in place and again after the fix.
          {r.verification?.rolled_back && ' The fix failed its final check, so it was rolled back.'}
        </p>
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <ProbeTable title="Before the fix" probe={before} />
          <ProbeTable title="After the fix" probe={after} />
        </div>
        {r.test_result && r.test_result.tests.length > 0 && (
          <div className="panel mt-4 p-4">
            <h3 className="text-lg">Tests</h3>
            <ul className="mt-2 space-y-1 text-sm">
              {r.test_result.tests.map((t) => (
                <li key={t.name} className="flex gap-2">
                  <span aria-hidden className={t.ok ? 'text-[var(--healthy)]' : 'text-[var(--broken)]'}>
                    {t.ok ? '✓' : '✕'}
                  </span>
                  <span>
                    {t.name}
                    <span className="sr-only">{t.ok ? ', passed' : ', failed'}</span>
                    {t.detail && <span className="block text-xs text-muted">{t.detail}</span>}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>

      <section aria-labelledby="chart-h">
        <h2 id="chart-h" className="text-2xl sm:text-3xl">Errors and response time</h2>
        <p className="mb-4 mt-2 max-w-3xl text-muted">
          {samples.isError
            ? 'The measurements for this run could not be loaded'
            : samples.data && !samples.data.samples.length
              ? 'No measurements were recorded for this run'
              : (takeaway ?? 'Loading the measurements')}
        </p>
        {samples.data && samples.data.samples.length > 0 && (
          <div className="panel p-3 sm:p-4">
            <SamplesChart data={samples.data} />
          </div>
        )}
      </section>

      {r.stages.length > 0 && (
        <section aria-labelledby="stage-h">
          <h2 id="stage-h" className="text-2xl sm:text-3xl">Time per stage</h2>
          <div className="panel mt-4 max-w-3xl p-5">
            <StageBars rows={r.stages.map((s) => ({ label: s.label, seconds: s.duration_s }))} />
          </div>
        </section>
      )}
    </article>
  );
}

function Facts({ rows }: { rows: [string, string, boolean?][] }) {
  return (
    <dl className="mt-4 space-y-1.5 text-sm">
      {rows.map(([k, v, match]) => (
        <div key={k} className="flex flex-wrap gap-x-3">
          <dt className="w-28 shrink-0 text-muted">{k}</dt>
          <dd className="min-w-0 break-all font-medium">
            {v}
            {match !== undefined && (
              <span className={match ? 'ml-2 text-[var(--healthy)]' : 'ml-2 text-[var(--broken)]'}>
                {match ? 'matches what we broke' : 'differs from what we broke'}
              </span>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}
