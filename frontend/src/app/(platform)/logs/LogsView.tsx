'use client';

import { useInfiniteQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useState } from 'react';

import { apiGet, qs } from '@/lib/api';
import { statusWord } from '@/lib/strip';
import { clock, cx, duration, humanise, TESTBED_NAMES, when } from '@/lib/format';
import type { LogEvent, RunSummary } from '@/lib/types';


const AGENTS = ['detect', 'investigate', 'diagnose', 'fix', 'test', 'approve', 'apply', 'verify', 'system', 'breaker'];
const KINDS: [string, string][] = [
  ['step', 'Steps'],
  ['thought', 'Reasoning'],
  ['tool', 'Tool use'],
  ['model_wait', 'Waiting for the model'],
  ['result', 'Results'],
  ['error', 'Errors'],
  ['stage', 'Stage changes'],
];
const STATUSES = ['fixed', 'failed', 'rejected', 'cancelled', 'awaiting_approval', 'investigating'];

type Mode = 'events' | 'runs';

export function LogsView() {
  const [mode, setMode] = useState<Mode>('events');
  const [draft, setDraft] = useState('');
  const [q, setQ] = useState('');
  const [agent, setAgent] = useState('');
  const [kind, setKind] = useState('');
  const [testbed, setTestbed] = useState('');
  const [status, setStatus] = useState('');

  return (
    <div>
      <h1 className="text-3xl sm:text-5xl">Logs</h1>
      <p className="mt-3 max-w-2xl text-lg text-muted">
        Every step every agent took, in every run. Open a row to see the raw record.
      </p>

      <div role="tablist" aria-label="What to show" className="mt-8 inline-flex rounded-full border border-[var(--line)] p-1">
        {(['events', 'runs'] as Mode[]).map((m) => (
          <button
            key={m}
            role="tab"
            type="button"
            aria-selected={mode === m}
            onClick={() => setMode(m)}
            className={cx('rounded-full px-4 py-1.5 text-sm font-medium', mode === m ? 'bg-[var(--ink)] text-[var(--paper)]' : 'text-muted')}
          >
            {m === 'events' ? 'Agent steps' : 'Runs'}
          </button>
        ))}
      </div>

      <form
        role="search"
        className="mt-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          setQ(draft.trim());
        }}
      >
        <label className="flex min-w-[14rem] flex-1 flex-col text-sm">
          <span className="mb-1 text-muted">Search</span>
          <input
            type="search"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={mode === 'events' ? 'For example: timeout, worker, database' : 'For example: votes'}
            className="h-11 rounded-full border border-[var(--line)] bg-[var(--panel)] px-4"
          />
        </label>
        {mode === 'events' ? (
          <>
            <Select label="Agent" value={agent} onChange={setAgent} options={AGENTS.map((a) => [a, humanise(a)])} />
            <Select label="Kind" value={kind} onChange={setKind} options={KINDS} />
          </>
        ) : (
          <>
            <Select label="App" value={testbed} onChange={setTestbed} options={Object.entries(TESTBED_NAMES)} />
            <Select label="Result" value={status} onChange={setStatus} options={STATUSES.map((s) => [s, statusWord(s)])} />
          </>
        )}
        <button type="submit" className="btn btn-primary">
          Search
        </button>
      </form>

      <div className="mt-6" role="tabpanel">
        {mode === 'events' ? <EventRows q={q} agent={agent} kind={kind} /> : <RunRows q={q} testbed={testbed} status={status} />}
      </div>
    </div>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: [string, string][];
}) {
  return (
    <label className="flex flex-col text-sm">
      <span className="mb-1 text-muted">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} className="h-11 rounded-full border border-[var(--line)] bg-[var(--panel)] px-4">
        <option value="">All</option>
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </label>
  );
}

function EventRows({ q, agent, kind }: { q: string; agent: string; kind: string }) {
  const res = useInfiniteQuery({
    queryKey: ['events', q, agent, kind],
    queryFn: ({ pageParam }) =>
      apiGet<{ events: LogEvent[]; next_before_id: number | null }>(`/events${qs({ q, agent, kind, limit: 100, before_id: pageParam })}`),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_before_id || null,
  });
  const rows = res.data?.pages.flatMap((p) => p.events) ?? [];
  return (
    <Rows
      res={res}
      count={rows.length}
      empty={q || agent || kind ? 'No agent steps match these filters' : 'No agent steps recorded yet. Break an app on the Demo screen to create some'}
    >
      {rows.map((e) => (
        <Row key={e.id} raw={e}>
          <span className="w-20 shrink-0 tabular-nums text-muted">{clock(e.at)}</span>
          <span className="w-24 shrink-0 font-medium">{humanise(e.agent)}</span>
          <span className="min-w-0 basis-full pl-7 sm:basis-0 sm:flex-1 sm:pl-0">
            <span className="font-medium">{e.kind === 'model_wait' ? 'Waiting for the model' : e.title}</span>
            {e.message && <span className="block text-muted">{e.message}</span>}
          </span>
        </Row>
      ))}
    </Rows>
  );
}

function RunRows({ q, testbed, status }: { q: string; testbed: string; status: string }) {
  const res = useInfiniteQuery({
    queryKey: ['runs', q, testbed, status],
    queryFn: ({ pageParam }) =>
      apiGet<{ runs: RunSummary[]; next_before: string | null }>(`/runs${qs({ q, testbed, status, limit: 50, before: pageParam })}`),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_before || null,
  });
  const rows = res.data?.pages.flatMap((p) => p.runs) ?? [];
  return (
    <Rows
      res={res}
      count={rows.length}
      empty={q || testbed || status ? 'No runs match these filters' : 'No runs yet. Break an app on the Demo screen to see one here'}
    >
      {rows.map((r) => (
        <Row key={r.id} raw={r}>
          <span className="w-28 shrink-0 text-muted">{when(r.created_at)}</span>
          <span className="min-w-0 basis-full pl-7 sm:basis-0 sm:flex-1 sm:pl-0">
            <span className="font-medium">{r.headline || TESTBED_NAMES[r.testbed_id] || r.testbed_id}</span>
            <span className="block text-muted">
              {TESTBED_NAMES[r.testbed_id] ?? r.testbed_id}, {statusWord(r.status)}, {duration(r.duration_s)}
            </span>
          </span>
          <Link href={`/report/${r.id}`} className="link shrink-0 font-medium" onClick={(e) => e.stopPropagation()}>
            Report
          </Link>
        </Row>
      ))}
    </Rows>
  );
}

interface Paged {
  isLoadingError: boolean;
  isPending: boolean;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  fetchNextPage: () => unknown;
}

export function Rows({ res, count, empty, children }: { res: Paged; count: number; empty: string; children: React.ReactNode }) {
  if (res.isLoadingError) return <p className="text-muted">The log could not be loaded because Aegis did not answer. Try the search again in a moment.</p>;
  if (res.isPending) return <div aria-busy="true" className="min-h-[16rem]" />;
  if (!count) return <p className="panel p-6 text-muted">{empty}</p>;
  return (
    <>
      <ul className="panel divide-y divide-[var(--soft)]">{children}</ul>
      {res.hasNextPage && (
        <button type="button" className="btn btn-quiet mt-4" disabled={res.isFetchingNextPage} onClick={() => res.fetchNextPage()}>
          {res.isFetchingNextPage ? 'Loading' : 'Show older'}
        </button>
      )}
    </>
  );
}

function Row({ raw, children }: { raw: unknown; children: React.ReactNode }) {
  // Raw JSON is built only for open rows: closed <details> content still widens the page.
  const [open, setOpen] = useState(false);
  return (
    <li>
      <details className="group" onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary className="flex cursor-pointer flex-wrap items-start gap-x-4 gap-y-1 px-4 py-3 text-sm marker:content-none hover:bg-[var(--paper)]">
          <span aria-hidden className="w-3 shrink-0 text-muted transition-transform group-open:rotate-90">
            ›
          </span>
          {children}
        </summary>
        {open && (
          <pre className="diff mx-4 mb-3 max-h-96 overflow-auto rounded-lg bg-[var(--soft)] p-3">{JSON.stringify(raw, null, 2)}</pre>
        )}
      </details>
    </li>
  );
}
