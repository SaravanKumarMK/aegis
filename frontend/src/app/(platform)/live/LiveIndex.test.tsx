import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { OFFLINE_TEXT } from '@/components/Banners';
import type { Status } from '@/lib/types';
import { status } from '@/test/fixtures';

import { LiveIndex } from './LiveIndex';

const q = vi.hoisted(() => ({ value: { data: undefined, isError: false } as { data: Status | undefined; isError: boolean } }));
vi.mock('@/lib/hooks', () => ({ useStatus: () => q.value, useCountdown: (s: number) => s }));
// Remembers the first id it was given, so a missing key shows the old run.
vi.mock('@/components/LiveRun', () => ({
  LiveRun: ({ id }: { id: string }) => {
    const [first] = useState(id);
    return <p>Showing {first}</p>;
  },
}));

const ui = () => (
  <QueryClientProvider client={new QueryClient()}>
    <LiveIndex />
  </QueryClientProvider>
);

describe('live index', () => {
  it('says the services are off when the API is unreachable on first load', () => {
    q.value = { data: undefined, isError: true };
    render(ui());
    expect(screen.getByText(OFFLINE_TEXT)).toBeInTheDocument();
  });

  it('starts fresh when a new run becomes active', () => {
    q.value = { data: status({ active_run_id: 'run_a' }), isError: false };
    const { rerender } = render(ui());
    expect(screen.getByText('Showing run_a')).toBeInTheDocument();
    q.value = { data: status({ active_run_id: 'run_b' }), isError: false };
    rerender(ui());
    expect(screen.getByText('Showing run_b')).toBeInTheDocument();
  });
});
