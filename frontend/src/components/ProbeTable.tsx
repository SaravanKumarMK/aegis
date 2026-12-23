import { clock } from '@/lib/format';
import type { Probe } from '@/lib/types';

export function ProbeTable({ title, probe }: { title: string; probe: Probe | null | undefined }) {
  return (
    <div className="panel p-4">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-lg">{title}</h3>
        {probe && (
          <span className={probe.ok ? 'font-medium text-[var(--healthy)]' : 'font-medium text-[var(--broken)]'}>
            {probe.ok ? 'Passed' : 'Failed'}
          </span>
        )}
      </div>
      {!probe ? (
        <p className="mt-2 text-sm text-muted">No check was recorded for this step</p>
      ) : (
        <>
          <p className="mt-1 text-xs text-muted">Ran at {clock(probe.at)}</p>
          <ul className="mt-3 divide-y divide-[var(--soft)]">
            {probe.steps.map((s) => (
              <li key={s.name} className="flex flex-wrap items-baseline gap-x-3 py-2 text-sm">
                <span aria-hidden className={s.ok ? 'text-[var(--healthy)]' : 'text-[var(--broken)]'}>
                  {s.ok ? '✓' : '✕'}
                </span>
                <span className="font-medium">{s.name}</span>
                <span className="sr-only">{s.ok ? 'passed' : 'failed'}</span>
                <span className="ml-auto tabular-nums text-muted">
                  {s.status !== null && `HTTP ${s.status}`}
                  {s.latency_ms !== null && `, ${Math.round(s.latency_ms)} ms`}
                </span>
                {s.detail && <span className="basis-full pl-6 text-xs text-muted">{s.detail}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
