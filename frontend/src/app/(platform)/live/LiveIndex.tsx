'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';

import { OfflineBanner } from '@/components/Banners';
import { LiveRun } from '@/components/LiveRun';
import { apiGet } from '@/lib/api';
import { useStatus } from '@/lib/hooks';
import type { RunSummary } from '@/lib/types';

export function LiveIndex() {
  const { data: status, isError } = useStatus();
  const last = useQuery({
    queryKey: ['runs', 'last'],
    queryFn: () => apiGet<{ runs: RunSummary[] }>('/runs?limit=1'),
    enabled: !!status && !status.active_run_id,
  });

  if (!status) return isError ? <OfflineBanner /> : <div aria-busy="true" className="min-h-[20rem]" />;
  if (status.active_run_id) return <LiveRun key={status.active_run_id} id={status.active_run_id} />;

  const prev = last.data?.runs[0];
  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">No agents are working right now</h1>
      <p className="mt-3 max-w-xl text-lg text-muted">
        Agents start when someone breaks an app. Start one on the Demo screen, then press Break it.
      </p>
      <div className="mt-8 flex flex-wrap items-center gap-4">
        <Link href="/demo" className="btn btn-primary">
          Go to the demo
        </Link>
        {prev && (
          <Link href={`/report/${prev.id}`} className="link font-medium">
            Read the last report
          </Link>
        )}
      </div>
    </div>
  );
}
