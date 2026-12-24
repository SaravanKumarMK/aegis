'use client';

import { useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useState } from 'react';

import { AppLinks } from '@/components/AppLinks';
import { OfflineBanner } from '@/components/Banners';
import { ServiceMap } from '@/components/ServiceMap';
import { Term } from '@/components/Term';
import { apiAction, ApiError, ensureSession } from '@/lib/api';
import { cx, duration } from '@/lib/format';
import { useCanAct, useRun, useStatus } from '@/lib/hooks';
import type { Status, TestbedInfo } from '@/lib/types';

function byLanguage(t: TestbedInfo): [string, string[]][] {
  const m = new Map<string, string[]>();
  for (const s of t.services) m.set(s.language, [...(m.get(s.language) ?? []), s.name]);
  return [...m.entries()];
}

function useAction() {
  const qc = useQueryClient();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function run<T>(name: string, fn: () => Promise<T>): Promise<T | undefined> {
    setPending(name);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not reach Aegis. Try again');
      return undefined;
    } finally {
      setPending(null);
      void qc.invalidateQueries({ queryKey: ['status'] });
    }
  }
  return { pending, error, run };
}

const APP_UP = new Set(['running', 'breaking', 'broken', 'patching']);

export function DemoView() {
  const { canAct, reason, status } = useCanAct();
  const action = useAction();
  const { isError } = useStatus();

  if (!status) {
    if (isError) return <OfflineBanner />;
    return (
      <div aria-busy="true" className="min-h-[28rem]">
        <h1 className="text-3xl sm:text-4xl">Demo</h1>
        <p className="mt-2 text-muted">Checking which demo apps are available</p>
      </div>
    );
  }

  const tb = status.testbed;
  const info = status.testbeds.find((t) => t.id === tb?.active);
  const errorNote = action.error && (
    <p role="alert" className="mt-4 font-medium text-[var(--broken)]">
      {action.error}
    </p>
  );

  if (!tb?.active || !info) {
    return (
      <>
        <Picker status={status} canAct={canAct} reason={reason} action={action} />
        {errorNote}
      </>
    );
  }
  // The app stays up while it is being broken, is broken or is being patched,
  // so those phases show the running view, not the start progress.
  if (!APP_UP.has(tb.phase)) {
    return (
      <>
        <Starting status={status} info={info} canAct={canAct} action={action} />
        {errorNote}
      </>
    );
  }
  return (
    <>
      <Running status={status} info={info} canAct={canAct} reason={reason} action={action} />
      {errorNote}
    </>
  );
}

type Action = ReturnType<typeof useAction>;

function Picker({ status, canAct, reason, action }: { status: Status; canAct: boolean; reason: string | null; action: Action }) {
  const [choice, setChoice] = useState(status.testbeds[0]?.id ?? 'voting');
  const chosen = status.testbeds.find((t) => t.id === choice);
  const noDemosLeft = status.caps.demos_left_today <= 0;

  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">Pick an app to break</h1>
      <p className="mt-3 max-w-2xl text-lg text-muted">
        Both are real open source apps made of several small services. Start one, use it, then plant a random bug.
      </p>

      <fieldset className="mt-8">
        <legend className="sr-only">Demo app</legend>
        <div className="grid gap-4 md:grid-cols-2">
          {status.testbeds.map((t) => (
            <label
              key={t.id}
              className={cx(
                'panel block cursor-pointer p-5 transition-colors has-[:focus-visible]:outline has-[:focus-visible]:outline-3 has-[:focus-visible]:outline-[var(--focus)]',
                choice === t.id ? 'border-2 border-[var(--ink)]' : 'border-2 border-transparent hover:border-[var(--line)]',
              )}
            >
              <input
                type="radio"
                name="testbed"
                value={t.id}
                checked={choice === t.id}
                onChange={() => setChoice(t.id)}
                className="sr-only"
              />
              <span className="flex items-baseline justify-between gap-3">
                <span className="font-[family-name:var(--font-display)] text-2xl font-semibold tracking-tight">{t.name}</span>
                <span aria-hidden className={cx('size-4 rounded-full border-2', choice === t.id ? 'border-[5px] border-[var(--ink)]' : 'border-[var(--line)]')} />
              </span>
              <span className="mt-1 block text-muted">{t.summary}</span>
              <span className="mt-4 block text-sm font-medium">
                {t.services.length} services in {byLanguage(t).length} languages
              </span>
              <span className="mt-2 block space-y-1 text-sm">
                {byLanguage(t).map(([lang, names]) => (
                  <span key={lang} className="flex gap-2">
                    <span className="w-24 shrink-0 text-muted">{lang}</span>
                    <span>{names.join(', ')}</span>
                  </span>
                ))}
              </span>
              <span className="mt-4 block text-sm text-muted">
                Starts in about {duration(t.approx_start_s)} and uses about {t.approx_memory_mb} MB of memory
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      <div className="mt-8 flex flex-wrap items-center gap-4">
        <button
          type="button"
          className="btn btn-primary"
          disabled={!canAct || noDemosLeft || action.pending !== null}
          onClick={() =>
            action.run('start', async () => {
              await ensureSession();
              await apiAction('/demo/start', { testbed_id: choice }, { renew: true });
            })
          }
        >
          {action.pending === 'start' ? 'Starting' : `Start the ${chosen?.name ?? 'app'}`}
        </button>
        {(reason || noDemosLeft) && (
          <p className="text-sm text-muted">{noDemosLeft ? 'Today’s demo limit is used up. Try again tomorrow' : reason}</p>
        )}
      </div>
    </div>
  );
}

function Starting({ status, info, canAct, action }: { status: Status; info: TestbedInfo; canAct: boolean; action: Action }) {
  const steps = status.testbed?.progress ?? [];
  const done = steps.filter((s) => s.status === 'done').length;
  const failed = steps.find((s) => s.status === 'failed');
  const pct = steps.length ? Math.round((done / steps.length) * 100) : 0;

  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">{failed ? `The ${info.name} did not start` : `Starting the ${info.name}`}</h1>
      <p className="mt-3 text-lg text-muted">
        {failed ? 'One step failed. Reset and try again.' : `This usually takes about ${duration(info.approx_start_s)}. You can open the app when every step is done.`}
      </p>

      <div className="mt-8 max-w-2xl">
        <div
          role="progressbar"
          aria-label="Startup progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={pct}
          className="h-2 overflow-hidden rounded-full bg-[var(--soft)]"
        >
          <div className="h-full bg-[var(--fixing)] transition-[width] duration-700" style={{ width: `${pct}%` }} />
        </div>
        <ol className="mt-5 space-y-2" aria-live="polite">
          {steps.map((s) => (
            <li key={s.step} className="flex items-baseline gap-3">
              <span
                aria-hidden
                className={cx(
                  'inline-block w-4 text-center',
                  s.status === 'done' && 'text-[var(--healthy)]',
                  s.status === 'failed' && 'text-[var(--broken)]',
                  s.status === 'running' && 'pulse',
                )}
              >
                {s.status === 'done' ? '✓' : s.status === 'failed' ? '✕' : s.status === 'running' ? '●' : '○'}
              </span>
              <span className={cx(s.status === 'pending' && 'text-muted')}>
                {s.step}
                <span className="sr-only">, {s.status}</span>
                {s.detail && <span className="block text-sm text-muted">{s.detail}</span>}
              </span>
            </li>
          ))}
          {!steps.length && <li className="text-muted">Waiting for the first step</li>}
        </ol>
      </div>

      <div className="mt-8">
        <ResetButton canAct={canAct} action={action} label={failed ? 'Reset and try again' : 'Cancel and reset'} />
      </div>
    </div>
  );
}

function Running({
  status,
  info,
  canAct,
  reason,
  action,
}: {
  status: Status;
  info: TestbedInfo;
  canAct: boolean;
  reason: string | null;
  action: Action;
}) {
  const router = useRouter();
  const tb = status.testbed!;
  const runId = status.active_run_id;
  const finished = status.strip === 'fixed' || status.strip === 'failed';
  const active = runId && !finished;
  const noModel = !status.llm_configured;

  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">
        {active ? `The agents are working on the ${info.name}` : finished ? `The run on the ${info.name} is over` : `The ${info.name} is running`}
      </h1>
      <p className="mt-3 max-w-2xl text-lg text-muted">
        {active
          ? 'Use the app to see it fail, then follow the agents as they look for the cause.'
          : finished
            ? 'Use the app to see how it behaves now, read the report, or break it again.'
            : 'Use it first so you know what working looks like. Then break it and watch the agents.'}
      </p>

      <div className="mt-8 flex flex-wrap items-center gap-3">
        {active ? (
          <Link href={`/live/${runId}`} className="btn btn-primary">
            Watch the agents
          </Link>
        ) : (
          <button
            type="button"
            className="btn btn-primary"
            disabled={!canAct || noModel || action.pending !== null}
            onClick={async () => {
              const res = await action.run('break', () => apiAction<{ run_id: string }>('/demo/break', undefined, { renew: true }));
              if (res?.run_id) router.push(`/live/${res.run_id}`);
            }}
          >
            {action.pending === 'break' ? 'Breaking' : finished ? 'Break it again' : 'Break it'}
          </button>
        )}
        <AppLinks appUrl={tb.app_url} resultsUrl={tb.results_url} />
        {finished && runId && (
          <Link href={`/report/${runId}`} className="link ml-1 font-medium">
            Read the report
          </Link>
        )}
      </div>
      {(reason || noModel) && !active && (
        <p className="mt-3 text-sm text-muted">{noModel ? 'The AI model is not set up, so the agents cannot run right now' : reason}</p>
      )}

      <section aria-labelledby="map-h" className="mt-12">
        <h2 id="map-h" className="text-2xl">How the {info.name} fits together</h2>
        <p className="mb-4 mt-1 text-muted">Each box is one service. A red box is the one that is failing or the one the agents blame.</p>
        <DiagnosedMap info={info} status={status} runId={active ? runId : null} />
      </section>

      <div className="mt-12 border-t border-[var(--line)] pt-6">
        <p className="mb-3 text-sm text-muted">
          Reset puts back the clean source, stops the app and frees the demo for the next visitor.{' '}
          A <Term name="probe">probe</Term> checks the app after every step.
        </p>
        <ResetButton canAct={canAct} action={action} label="Reset the demo" />
      </div>
    </div>
  );
}

function DiagnosedMap({ info, status, runId }: { info: TestbedInfo; status: Status; runId: string | null }) {
  const run = useRun(runId ?? '');
  const diagnosed = runId ? run.data?.diagnosis?.service : null;
  return <ServiceMap testbedId={info.id} services={info.services} states={status.testbed?.services} diagnosed={diagnosed} />;
}

function ResetButton({ canAct, action, label }: { canAct: boolean; action: Action; label: string }) {
  return (
    <button
      type="button"
      className="btn btn-quiet"
      disabled={!canAct || action.pending !== null}
      onClick={() => action.run('reset', () => apiAction('/demo/reset', undefined, { renew: true }))}
    >
      {action.pending === 'reset' ? 'Resetting' : label}
    </button>
  );
}
