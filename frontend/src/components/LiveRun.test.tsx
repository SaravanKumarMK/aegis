import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { RunDetail, RunStatus } from '@/lib/types';
import { run } from '@/test/fixtures';

import { LiveRun } from './LiveRun';

const state = vi.hoisted(() => ({ run: undefined as RunDetail | undefined, feed: null as RunStatus | null }));
vi.mock('@/lib/hooks', () => ({
  useRun: () => ({ data: state.run, error: null }),
  useRunEvents: () => ({ events: [], status: state.feed, strip: null, error: null }),
  useCanAct: () => ({ canAct: true, reason: null, status: undefined }),
}));

function show(r: RunDetail, feed: RunStatus) {
  state.run = r;
  state.feed = feed;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LiveRun id="run_1" />
    </QueryClientProvider>,
  );
}

describe('live run approval', () => {
  it('offers approval when the run itself is waiting with a patch', () => {
    show(run(), 'awaiting_approval');
    expect(screen.getByRole('button', { name: 'Approve fix' })).toBeInTheDocument();
  });

  it('hides approval while the run detail is still stale', () => {
    show(run({ status: 'testing', patch: null }), 'awaiting_approval');
    expect(screen.queryByRole('button', { name: 'Approve fix' })).not.toBeInTheDocument();
  });

  it('hides approval when there is no patch to approve', () => {
    show(run({ patch: null }), 'awaiting_approval');
    expect(screen.queryByRole('button', { name: 'Approve fix' })).not.toBeInTheDocument();
  });
});
