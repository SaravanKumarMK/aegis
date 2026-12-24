import { cx } from '@/lib/format';
import type { ServiceInfo, ServiceState } from '@/lib/types';

// Static layouts, readable at a glance. Voting is a pipeline; Boutique is the
// frontend fanning out to the services behind it.
const VOTING_ORDER = ['vote', 'redis', 'worker', 'db', 'result'];
const VOTING_ROLE: Record<string, string> = {
  vote: 'Takes votes',
  redis: 'Queues votes',
  worker: 'Moves votes to the database',
  db: 'Stores votes',
  result: 'Shows the tally',
};

type Mark = 'diagnosed' | 'fixed' | 'unhealthy' | null;

function markFor(name: string, diagnosed: string | null | undefined, states: ServiceState[] | undefined, fixed = false): Mark {
  if (diagnosed && diagnosed === name) return fixed ? 'fixed' : 'diagnosed';
  const s = states?.find((x) => x.name === name);
  if (s && (s.health === 'unhealthy' || (s.state !== 'running' && s.state !== 'starting'))) return 'unhealthy';
  return null;
}

/** `known` is false when there is no live state for the service: its dot stays neutral, not green. */
function Node({ name, sub, mark, known }: { name: string; sub?: string; mark: Mark; known: boolean }) {
  return (
    <div
      data-testid={`svc-${name}`}
      data-mark={mark ?? 'ok'}
      className={cx(
        'min-w-0 rounded-xl border px-3 py-2.5',
        mark === 'fixed' ? 'border-[var(--healthy)] bg-[var(--add-bg)]' : mark ? 'border-[var(--broken)] bg-[var(--del-bg)]' : 'border-[var(--line)] bg-[var(--panel)]',
      )}
    >
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          className={cx(
            'size-2 shrink-0 rounded-full',
            mark && mark !== 'fixed' ? 'pulse bg-[var(--broken)]' : mark === 'fixed' || known ? 'bg-[var(--healthy)]' : 'bg-[var(--idle)]',
          )}
        />
        <span className="truncate font-medium">{name}</span>
      </div>
      {(sub || mark) && (
        <p className={cx('mt-0.5 text-xs', mark === 'fixed' ? 'font-medium text-[var(--healthy)]' : mark ? 'font-medium text-[var(--broken)]' : 'text-muted')}>
          {mark === 'fixed' ? 'Fixed here' : mark === 'diagnosed' ? 'The agents blame this one' : mark === 'unhealthy' ? 'Not healthy' : sub}
        </p>
      )}
    </div>
  );
}

const Arrow = ({ vertical, compact }: { vertical?: boolean; compact?: boolean }) => (
  <span
    aria-hidden
    className={cx('self-center text-muted', compact ? (vertical ? '' : 'hidden') : vertical ? 'md:hidden' : 'hidden md:inline')}
  >
    {vertical ? '↓' : '→'}
  </span>
);

export function ServiceMap({
  testbedId,
  services,
  states,
  diagnosed,
  compact = false,
  fixed = false,
}: {
  testbedId: string;
  /** Narrow column (the Live sidebar): always stack vertically. */
  compact?: boolean;
  /** The diagnosed service has been repaired: show it green, not red. */
  fixed?: boolean;
  services: ServiceInfo[];
  states?: ServiceState[];
  diagnosed?: string | null;
}) {
  const lang = new Map(services.map((s) => [s.name, s.language]));
  const known = (name: string) => !!states?.some((x) => x.name === name);
  const describe = `Map of the ${testbedId === 'voting' ? 'voting app' : 'shop'} services` +
    (diagnosed ? `. The agents think ${diagnosed} is broken` : '');

  if (testbedId === 'voting') {
    const names = [...VOTING_ORDER.filter((n) => lang.has(n) || !services.length), ...services.map((s) => s.name).filter((n) => !VOTING_ORDER.includes(n))];
    return (
      <figure aria-label={describe}>
        <ol className={cx('flex flex-col gap-2', !compact && 'md:flex-row md:items-stretch')}>
          {names.map((n, i) => (
            <li key={n} className="contents">
              <div className={compact ? undefined : 'md:flex-1'}>
                <Node name={n} sub={[VOTING_ROLE[n], lang.get(n)].filter(Boolean).join(', ')} mark={markFor(n, diagnosed, states, fixed)} known={known(n)} />
              </div>
              {i < names.length - 1 && (
                <>
                  <Arrow compact={compact} />
                  <Arrow vertical compact={compact} />
                </>
              )}
            </li>
          ))}
        </ol>
      </figure>
    );
  }

  const front = services.find((s) => s.name === 'frontend');
  const rest = services.filter((s) => s.name !== 'frontend' && s.name !== 'loadgenerator');
  return (
    <figure aria-label={describe}>
      <div className="mx-auto max-w-xs">
        <Node name="frontend" sub={['The shop website', front?.language].filter(Boolean).join(', ')} mark={markFor('frontend', diagnosed, states, fixed)} known={known('frontend')} />
      </div>
      <div aria-hidden className="mx-auto h-5 w-px bg-[var(--line)]" />
      <p className="mb-2 text-center text-xs text-muted">calls each of these</p>
      <ul className={cx('grid grid-cols-2 gap-2', !compact && 'sm:grid-cols-3 lg:grid-cols-5')}>
        {rest.map((s) => (
          <li key={s.name}>
            <Node name={s.name} sub={s.language} mark={markFor(s.name, diagnosed, states, fixed)} known={known(s.name)} />
          </li>
        ))}
      </ul>
    </figure>
  );
}
