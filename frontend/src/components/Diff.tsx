import { cx } from '@/lib/format';

/** A unified diff with added and removed lines tinted; the +/- markers stay for colour-blind readers. */
export function Diff({ diff, label = 'Code change' }: { diff: string; label?: string }) {
  const lines = diff.replace(/\n$/, '').split('\n');
  return (
    <figure className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
      <figcaption className="sr-only">{label}</figcaption>
      <pre className="diff py-3" tabIndex={0} aria-label={label}>
        {lines.map((l, i) => (
          <div
            key={i}
            className={cx(
              'px-4',
              l.startsWith('+') && !l.startsWith('+++') && 'bg-[var(--add-bg)]',
              l.startsWith('-') && !l.startsWith('---') && 'bg-[var(--del-bg)]',
              (l.startsWith('@@') || l.startsWith('+++') || l.startsWith('---')) && 'text-muted',
            )}
          >
            {l || ' '}
          </div>
        ))}
      </pre>
    </figure>
  );
}
