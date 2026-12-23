'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';

import { useStatus } from '@/lib/hooks';
import { stripView } from '@/lib/strip';
import type { Status } from '@/lib/types';

import { AppLinks } from './AppLinks';

export function StatusStripView({ status, unreachable }: { status: Status | undefined; unreachable: boolean }) {
  const pathname = usePathname();
  const view = unreachable
    ? { label: 'Unknown', hint: 'Aegis cannot reach its server right now. Trying again', tone: 'var(--idle)' }
    : status
      ? { ...stripView(status.strip) }
      : { label: 'Checking', hint: 'Looking at the demo services', tone: 'var(--idle)' };
  // The API reports `idle` until the app is up; say what is actually happening.
  if (status?.strip === 'idle' && status.testbed?.active && status.testbed.phase !== 'running') {
    view.hint = 'An app is starting up';
  }
  const runId = status?.active_run_id;
  const onLive = pathname?.startsWith('/live');

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="status-strip"
      className="text-white transition-colors duration-500"
      style={{ background: view.tone }}
    >
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 sm:px-8">
        <p className="flex flex-wrap items-baseline gap-x-3">
          <strong className="text-base font-semibold">{view.label}</strong>
          <span className="text-sm text-white/90">{view.hint}</span>
        </p>
        <span className="ml-auto flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
          {runId && (status?.strip === 'fixed' || status?.strip === 'failed') ? (
            !pathname?.startsWith('/report/' + runId) && (
              <Link href={`/report/${runId}`} className="link font-medium text-white">
                Read the report
              </Link>
            )
          ) : (
            runId &&
            !onLive && (
              <Link href={`/live/${runId}`} className="link font-medium text-white">
                Watch the agents
              </Link>
            )
          )}
          <AppLinks appUrl={status?.testbed?.app_url} resultsUrl={status?.testbed?.results_url} tone="onColour" />
        </span>
      </div>
    </div>
  );
}

export function StatusStrip() {
  const { data, isError } = useStatus();
  return <StatusStripView status={data} unreachable={isError && !data} />;
}
