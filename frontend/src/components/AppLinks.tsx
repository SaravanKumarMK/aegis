import { cx } from '@/lib/format';

/** "Open the app" and, for the voting app, "Open results". Always new tabs. */
export function AppLinks({
  appUrl,
  resultsUrl,
  className,
  tone = 'ink',
}: {
  appUrl: string | null | undefined;
  resultsUrl?: string | null;
  className?: string;
  tone?: 'ink' | 'onColour';
}) {
  if (!appUrl && !resultsUrl) return null;
  const cls = tone === 'onColour' ? 'link font-medium text-white' : 'btn btn-quiet';
  return (
    <span className={cx('flex flex-wrap items-center gap-x-4 gap-y-2', className)}>
      {appUrl && (
        <a href={appUrl} target="_blank" rel="noopener noreferrer" className={cls}>
          Open the app<span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
      {resultsUrl && (
        <a href={resultsUrl} target="_blank" rel="noopener noreferrer" className={cls}>
          Open results<span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
    </span>
  );
}
