import type { Strip } from './types';

export interface StripView {
  label: string;
  /** One plain sentence: what is happening and what the visitor can do. */
  hint: string;
  /** CSS colour token used for the band. */
  tone: string;
}

const VIEWS: Record<Strip, StripView> = {
  idle: { label: 'No demo running', hint: 'Pick an app on the Demo screen to start', tone: 'var(--idle)' },
  healthy: { label: 'Healthy', hint: 'The app works. Try it, then break it', tone: 'var(--healthy)' },
  broken: { label: 'Broken', hint: 'A real bug was planted. The agents are about to look', tone: 'var(--broken)' },
  investigating: { label: 'Investigating', hint: 'The agents are reading logs and code', tone: 'var(--investigating)' },
  awaiting_approval: { label: 'Awaiting approval', hint: 'A fix is ready. Review it and decide', tone: 'var(--approval)' },
  fixing: { label: 'Fixing', hint: 'The fix is being applied and checked', tone: 'var(--fixing)' },
  fixed: { label: 'Fixed', hint: 'The app works again. Read the report', tone: 'var(--healthy)' },
  failed: { label: 'Failed', hint: 'The agents could not fix it. The report says why', tone: 'var(--failed)' },
};

export function stripView(strip: Strip | string | null | undefined): StripView {
  return VIEWS[(strip ?? 'idle') as Strip] ?? VIEWS.idle;
}

/** Plain word for a run status, for tables and logs. */
export const statusWord = (s: string) => (s === 'rejected' ? 'Rejected' : s === 'cancelled' ? 'Cancelled' : stripView(statusToStrip(s)).label);

function statusToStrip(s: string): string {
  if (s === 'fixed' || s === 'failed' || s === 'awaiting_approval' || s === 'broken') return s;
  if (s === 'applying' || s === 'verifying' || s === 'fixing' || s === 'testing') return 'fixing';
  if (s === 'breaking') return 'broken';
  return 'investigating';
}
