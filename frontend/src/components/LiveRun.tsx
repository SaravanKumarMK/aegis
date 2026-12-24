'use client';

import { useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useEffect } from 'react';

import { ApiError } from '@/lib/api';
import { duration, TESTBED_NAMES } from '@/lib/format';
import { useCanAct, useRun, useRunEvents } from '@/lib/hooks';
import { stripView } from '@/lib/strip';
import { TERMINAL } from '@/lib/types';

import { AppLinks } from './AppLinks';
import { ApprovalPanel } from './ApprovalPanel';
import { ServiceMap } from './ServiceMap';
import { Term } from './Term';
import { Timeline } from './Timeline';

export function LiveRun({ id }: { id: string }) {
  const qc = useQueryClient();
  const run = useRun(id);
  const feed = useRunEvents(id);
  const { canAct, reason, status } = useCanAct();
  const runStatus = feed.status ?? run.data?.status ?? null;

  // A status change usually means new diagnosis, patch or test data on the run.
  useEffect(() => {
    if (runStatus) void qc.invalidateQueries({ queryKey: ['run', id] });
  }, [runStatus, id, qc]);

  if (run.error instanceof ApiError && run.error.status === 404) {
    return (
      <div>
        <h1 className="text-3xl">This run does not exist</h1>
        <p className="mt-2 text-muted">
          It may have been cleared. <Link href="/logs" className="link">See all runs</Link>
        </p>
      </div>
    );
  }

  const r = run.data;
  const terminal = runStatus ? TERMINAL.has(runStatus) : false;
  const info = status?.testbeds.find((t) => t.id === r?.testbed_id);
  const sameTestbed = status?.testbed?.active === r?.testbed_id;
  const appUrl = r?.app_url ?? (sameTestbed ? status?.testbed?.app_url : null);
  const resultsUrl = sameTestbed ? status?.testbed?.results_url : null;
  const view = stripView(feed.strip ?? r?.strip);

  return (
    <div>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-3xl sm:text-5xl">{r?.headline || `Agents at work on the ${TESTBED_NAMES[r?.testbed_id ?? ''] ?? 'app'}`}</h1>
          <p className="mt-3 text-lg text-muted">
            <span className="font-medium" style={{ color: view.tone }}>
              {view.label}
            </span>
            {r && (
              <>
                {', '}
                {terminal ? `took ${duration(r.duration_s)}` : `${duration(r.duration_s)} so far`}, {r.model_calls} <Term name="model">model</Term> {r.model_calls === 1 ? 'call' : 'calls'}
              </>
            )}
          </p>
          {r && r.attempt > 1 && (
            <p className="mt-2 text-muted">
              Attempt {r.attempt}: the last fix did not hold, so it was rolled back and the agents are trying again with what they learned
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {terminal && (
            <Link href={`/report/${id}`} className="btn btn-primary">
              Read the report
            </Link>
          )}
          <AppLinks appUrl={appUrl} resultsUrl={resultsUrl} />
        </div>
      </div>

      {feed.error && <p className="mt-4 text-sm text-muted">Lost contact with Aegis for a moment. Retrying</p>}
      {r?.error && (
        <p role="alert" className="mt-4 rounded-lg bg-[var(--del-bg)] px-4 py-3 font-medium">
          {r.error}
        </p>
      )}

      {/* The feed can move ahead of a stale `r`; show approve only once the run itself has a patch waiting. */}
      {r?.status === 'awaiting_approval' && r.patch && runStatus === 'awaiting_approval' && (
        <div className="mt-8">
          <ApprovalPanel run={r} canAct={canAct} reason={reason} />
        </div>
      )}

      <div className="mt-10 grid gap-10 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <section aria-labelledby="tl-h">
          <h2 id="tl-h" className="mb-5 text-2xl">What the agents are doing</h2>
          <Timeline events={feed.events} status={runStatus} />
        </section>
        {info && (
          <aside aria-labelledby="map-h" className="lg:sticky lg:top-6 lg:self-start">
            <h2 id="map-h" className="text-xl">Where the problem is</h2>
            <p className="mb-3 mt-1 text-sm text-muted">
              {r?.diagnosis ? `The agents blame ${r.diagnosis.service}` : 'Highlighted once the agents name a service'}
            </p>
            <ServiceMap
              testbedId={info.id}
              services={info.services}
              states={sameTestbed ? status?.testbed?.services : undefined}
              diagnosed={r?.diagnosis?.service}
              compact
              fixed={runStatus === 'fixed'}
            />
          </aside>
        )}
      </div>
    </div>
  );
}
