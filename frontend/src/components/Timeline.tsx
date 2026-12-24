import { clock, cx } from '@/lib/format';
import type { RunEvent, RunStatus } from '@/lib/types';
import { TERMINAL } from '@/lib/types';

export const STAGES = [
  { key: 'detect', label: 'Detect', does: 'Uses the app and reads its health to notice that something broke' },
  { key: 'investigate', label: 'Investigate', does: 'Reads logs and code and tests ideas about what went wrong' },
  { key: 'diagnose', label: 'Diagnose', does: 'Names the root cause and the evidence behind it' },
  { key: 'fix', label: 'Fix', does: 'Writes a code change for the cause it found' },
  { key: 'test', label: 'Test', does: 'Builds the change in a safe copy and checks the app works' },
  { key: 'approve', label: 'Approve', does: 'Waits for a person to accept or reject the fix' },
  { key: 'apply', label: 'Apply and verify', does: 'Rebuilds the real service and checks the app again' },
] as const;

type StageKey = (typeof STAGES)[number]['key'] | 'setup';

const stageOf = (agent: string): StageKey =>
  agent === 'verify' ? 'apply' : STAGES.some((s) => s.key === agent) ? (agent as StageKey) : 'setup';

const STATUS_STAGE: Partial<Record<RunStatus, StageKey>> = {
  breaking: 'setup',
  broken: 'detect',
  detecting: 'detect',
  investigating: 'investigate',
  diagnosing: 'diagnose',
  fixing: 'fix',
  testing: 'test',
  awaiting_approval: 'approve',
  applying: 'apply',
  verifying: 'apply',
};

type State = 'done' | 'active' | 'pending' | 'failed';

export function Timeline({ events, status }: { events: RunEvent[]; status: RunStatus | null }) {
  const groups = new Map<StageKey, RunEvent[]>();
  // System events (a stopped run, an outage) belong to the stage that was
  // running when they happened, not to the setup stage.
  let running: StageKey = 'setup';
  for (const e of events) {
    const k: StageKey = e.agent === 'system' ? running : stageOf(e.agent);
    if (e.agent !== 'system') running = k;
    groups.set(k, [...(groups.get(k) ?? []), e]);
  }
  const order: StageKey[] = ['setup', ...STAGES.map((s) => s.key)];
  const lastWithEvents = order.reduce((acc, k, i) => (groups.has(k) ? i : acc), -1);
  const fromStatus = status ? STATUS_STAGE[status] : undefined;
  const currentIdx = Math.max(lastWithEvents, fromStatus ? order.indexOf(fromStatus) : -1);
  const terminal = status ? TERMINAL.has(status) : false;
  const latest = events[events.length - 1];

  const stateOf = (k: StageKey): State => {
    const i = order.indexOf(k);
    if (status === 'fixed') return groups.has(k) || i <= currentIdx ? 'done' : 'pending';
    if (i < currentIdx) return 'done';
    // Every terminal status but fixed (handled above) stopped the run here.
    if (i === currentIdx) return terminal ? 'failed' : 'active';
    return 'pending';
  };

  const setup = groups.get('setup');
  return (
    <ol className="relative space-y-1" aria-label="What each agent is doing">
      {setup && (
        <StageItem n={0} label="Breaking the app" does="A random bug is planted somewhere in the source" state={stateOf('setup')}>
          <EventList events={setup} live={!terminal} latest={latest} />
        </StageItem>
      )}
      {STAGES.map((s, i) => {
        const evs = groups.get(s.key) ?? [];
        const st = stateOf(s.key);
        return (
          <StageItem key={s.key} n={i + 1} label={s.label} does={s.does} state={st}>
            {s.key === 'approve' && status === 'awaiting_approval' && (
              <p className="text-sm font-medium text-[var(--approval)]">Waiting for you to approve or reject the fix below</p>
            )}
            {evs.length > 0 && <EventList events={evs} live={!terminal} latest={latest} />}
          </StageItem>
        );
      })}
    </ol>
  );
}

const DOT: Record<State, string> = {
  done: 'bg-[var(--healthy)] border-[var(--healthy)] text-white',
  active: 'bg-[var(--panel)] border-[var(--ink)] text-[var(--ink)]',
  pending: 'bg-[var(--paper)] border-[var(--line)] text-muted',
  failed: 'bg-[var(--broken)] border-[var(--broken)] text-white',
};
const STATE_WORD: Record<State, string> = { done: 'done', active: 'working now', pending: 'not started', failed: 'stopped here' };

function StageItem({
  n,
  label,
  does,
  state,
  children,
}: {
  n: number;
  label: string;
  does: string;
  state: State;
  children?: React.ReactNode;
}) {
  return (
    <li className="grid grid-cols-[2rem_1fr] gap-x-4" data-testid={`stage-${n}`} data-state={state}>
      <div className="flex flex-col items-center">
        <span
          aria-hidden
          className={cx('grid size-8 place-items-center rounded-full border-2 text-sm font-semibold', DOT[state], state === 'active' && 'pulse')}
        >
          {state === 'done' ? '✓' : n}
        </span>
        <span aria-hidden className="w-px flex-1 bg-[var(--line)]" />
      </div>
      <div className="pb-6">
        <h3 className="text-lg">
          {label}
          <span className="sr-only">, {STATE_WORD[state]}</span>
        </h3>
        <p className="text-sm text-muted">{does}</p>
        {children && <div className="mt-3 space-y-2">{children}</div>}
      </div>
    </li>
  );
}

function EventList({ events, live, latest }: { events: RunEvent[]; live: boolean; latest: RunEvent | undefined }) {
  return (
    <ul className="space-y-2">
      {events.map((e) => {
        const waiting = e.kind === 'model_wait';
        const current = live && latest?.seq === e.seq;
        return (
          <li
            key={e.seq}
            className={cx(
              'rounded-lg border px-3 py-2 text-sm',
              e.kind === 'error' ? 'border-[var(--broken)] bg-[var(--del-bg)]' : 'border-[var(--soft)] bg-[var(--panel)]',
            )}
          >
            <div className="flex flex-wrap items-baseline gap-x-2">
              {waiting && <span aria-hidden className={cx('size-2 self-center rounded-full bg-[var(--investigating)]', current && 'pulse')} />}
              <span className="font-medium">{waiting ? 'Waiting for the model' : e.title}</span>
              <time className="ml-auto text-xs tabular-nums text-muted" dateTime={e.at}>
                {clock(e.at)}
              </time>
            </div>
            {e.message && (
              <p className={cx('mt-0.5', e.kind === 'thought' ? 'text-[var(--ink)]' : 'text-muted')}>
                {e.kind === 'thought' && <span className="font-medium">Why: </span>}
                {e.message}
              </p>
            )}
          </li>
        );
      })}
    </ul>
  );
}
