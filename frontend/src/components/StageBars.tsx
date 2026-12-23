import { duration } from '@/lib/format';

/** Horizontal duration bars. Plain HTML: readable, accessible, no chart library. */
export function StageBars({ rows }: { rows: { label: string; seconds: number | null }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.seconds ?? 0));
  return (
    <dl className="space-y-2">
      {rows.map((r) => (
        <div key={r.label} className="grid grid-cols-[7.5rem_1fr_5.5rem] items-center gap-3 text-sm sm:grid-cols-[9rem_1fr_6rem]">
          <dt className="truncate">{r.label}</dt>
          <dd aria-hidden className="h-3 overflow-hidden rounded-full bg-[var(--soft)]">
            <div className="h-full rounded-full bg-[var(--fixing)]" style={{ width: `${((r.seconds ?? 0) / max) * 100}%` }} />
          </dd>
          <dd className="text-right tabular-nums text-muted">{duration(r.seconds)}</dd>
        </div>
      ))}
    </dl>
  );
}
