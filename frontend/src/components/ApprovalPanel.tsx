'use client';

import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { apiAction, ApiError } from '@/lib/api';
import type { RunDetail } from '@/lib/types';

import { Diff } from './Diff';
import { Term } from './Term';

const CONFIDENCE: Record<string, { word: string; note: string }> = {
  high: { word: 'High', note: 'Several independent pieces of evidence agree' },
  medium: { word: 'Medium', note: 'The evidence points this way but does not settle it' },
  low: { word: 'Low', note: 'This is the best guess, with little evidence' },
  unknown: { word: 'Unknown', note: 'The agents could not tell from the evidence they found' },
};

export function ApprovalPanel({ run, canAct, reason }: { run: RunDetail; canAct: boolean; reason: string | null }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null);
  const [done, setDone] = useState<'approve' | 'reject' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const d = run.diagnosis;
  const conf = CONFIDENCE[d?.confidence ?? 'unknown'] ?? CONFIDENCE.unknown!;

  async function decide(action: 'approve' | 'reject') {
    setBusy(action);
    setError(null);
    try {
      await apiAction(`/runs/${encodeURIComponent(run.id)}/${action}`);
      setDone(action);
      void qc.invalidateQueries({ queryKey: ['run', run.id] });
      void qc.invalidateQueries({ queryKey: ['status'] });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not reach Aegis. Try again');
    } finally {
      setBusy(null);
    }
  }

  return (
    <section aria-labelledby="approve-h" className="panel border-2 border-[var(--approval)] p-5 sm:p-6">
      <h2 id="approve-h" className="text-2xl sm:text-3xl">A fix is ready for your decision</h2>
      <p className="mt-1 text-muted">Nothing changes in the app until you approve it</p>

      {d && (
        <div className="mt-6 grid gap-6 lg:grid-cols-[1fr_16rem]">
          <div>
            <h3 className="text-lg">What went wrong</h3>
            <p className="mt-1 font-medium">{d.root_cause}</p>
            <p className="mt-2 text-muted">{d.explanation}</p>
            <p className="mt-2 text-sm text-muted">
              In <span className="font-medium text-[var(--ink)]">{d.service}</span>, file{' '}
              <code className="font-[family-name:var(--font-mono)] text-[0.85em]">{d.file}</code>
            </p>
          </div>
          <div className="rounded-xl bg-[var(--soft)] p-4">
            <p className="text-sm text-muted">
              <Term name="confidence">Confidence</Term>
            </p>
            <p className="text-2xl font-semibold">{conf.word}</p>
            <p className="text-sm text-muted">{conf.note}</p>
          </div>
        </div>
      )}

      {d && d.evidence.length > 0 && (
        <div className="mt-6">
          <h3 className="text-lg">
            The <Term name="evidence">evidence</Term>
          </h3>
          <ul className="mt-2 space-y-2">
            {d.evidence.map((e) => (
              <li key={e.id} className="rounded-lg border border-[var(--soft)] px-3 py-2 text-sm">
                {e.summary}
                <span className="block text-xs text-muted">From {e.source.replace(':', ', ')}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {run.patch && (
        <div className="mt-6">
          <h3 className="text-lg">
            The proposed <Term name="diff">code change</Term>
          </h3>
          <p className="mb-3 mt-1 text-muted">{run.patch.summary}</p>
          <Diff diff={run.patch.diff} label="Proposed code change" />
        </div>
      )}

      {run.test_result && (
        <p className="mt-4 text-sm">
          {run.test_result.ok
            ? 'Tested in a safe copy: it builds, and the app works with this change.'
            : 'Tested in a safe copy: the checks did not all pass. You can still reject it.'}{' '}
          {run.test_result.reproduced && 'The agents first reproduced the failure, then saw it go away.'}
        </p>
      )}

      <div className="mt-6 flex flex-wrap items-center gap-3">
        {done ? (
          <p role="status" className="font-medium">
            {done === 'approve' ? 'Approved. The fix is being applied and checked' : 'Rejected. Nothing in the app was changed'}
          </p>
        ) : (
          <>
            <button type="button" className="btn btn-primary" disabled={!canAct || busy !== null} onClick={() => decide('approve')}>
              {busy === 'approve' ? 'Approving' : 'Approve fix'}
            </button>
            <button type="button" className="btn btn-quiet" disabled={!canAct || busy !== null} onClick={() => decide('reject')}>
              {busy === 'reject' ? 'Rejecting' : 'Reject fix'}
            </button>
            {!canAct && reason && <p className="text-sm text-muted">{reason}</p>}
          </>
        )}
        {error && (
          <p role="alert" className="basis-full text-sm font-medium text-[var(--broken)]">
            {error}
          </p>
        )}
      </div>
    </section>
  );
}
