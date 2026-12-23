'use client';

import { countdown } from '@/lib/format';
import { useCountdown, useStatus } from '@/lib/hooks';
import type { Status } from '@/lib/types';

export const OFFLINE_TEXT = 'Aegis works only while its demo services are turned on. They are off right now.';

export function OfflineBanner() {
  return (
    <div role="alert" className="panel border-[var(--broken)] px-5 py-4">
      <p className="font-medium">{OFFLINE_TEXT}</p>
      <p className="mt-1 text-sm text-muted">
        You can still read past reports, analytics and logs. This page reconnects by itself when the services return.
      </p>
    </div>
  );
}

export function BusyBanner({ secondsLeft }: { secondsLeft: number }) {
  const left = useCountdown(secondsLeft);
  return (
    <div role="status" className="panel px-5 py-4">
      <p className="font-medium">Someone is running a demo</p>
      <p className="mt-1 text-sm text-muted">
        It frees up in at most <span className="font-semibold tabular-nums text-[var(--ink)]">{countdown(left)}</span>.
        You can watch their run, or read past reports while you wait.
      </p>
    </div>
  );
}

export function BannersView({ status }: { status: Status | undefined }) {
  if (!status) return null;
  if (!status.services_online) return <OfflineBanner />;
  if (status.session.held && !status.session.mine) return <BusyBanner secondsLeft={status.session.seconds_left} />;
  return null;
}

export function Banners() {
  const { data } = useStatus();
  return <BannersView status={data} />;
}
