'use client';

import dynamic from 'next/dynamic';

// Reserve the chart's height while it loads, so nothing shifts.
const placeholder = () => <div aria-hidden style={{ height: 280 }} className="rounded-lg bg-[var(--soft)]/50" />;

export const SamplesChart = dynamic(() => import('./charts').then((m) => m.SamplesChart), { ssr: false, loading: placeholder });
export const GroupedBars = dynamic(() => import('./charts').then((m) => m.GroupedBars), {
  ssr: false,
  loading: placeholder,
}) as typeof import('./charts').GroupedBars;
