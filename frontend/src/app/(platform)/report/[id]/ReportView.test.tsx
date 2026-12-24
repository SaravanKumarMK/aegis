import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Report, RunStatus } from '@/lib/types';
import { run } from '@/test/fixtures';

import { ReportView } from './ReportView';

vi.mock('@/components/LazyCharts', () => ({ SamplesChart: () => null, GroupedBars: () => null }));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const report = (status: RunStatus): Report => ({
  ...run({ status, strip: status === 'fixed' ? 'fixed' : 'awaiting_approval' }),
  broken: null,
  found: null,
  match: null,
  hidden_reason: null,
});
const noSamples = () => json({ samples: [], markers: [] });

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ReportView id="run_1" />
    </QueryClientProvider>,
  );
  return client;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('report screen', () => {
  it('keeps the loaded report when a refetch fails', async () => {
    let reports = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => (url.endsWith('/samples') ? noSamples() : reports++ ? json({}, 500) : json(report('fixed')))),
    );
    const client = show();
    expect(await screen.findByText('Votes are not reaching the database')).toBeInTheDocument();
    await act(() => client.refetchQueries({ queryKey: ['report', 'run_1'] }));
    expect(screen.getByText('Votes are not reaching the database')).toBeInTheDocument();
    expect(screen.queryByText('The report could not be loaded')).not.toBeInTheDocument();
  });

  it('stops polling a report that does not exist', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async (url: string) => (url.endsWith('/samples') ? noSamples() : json({ error: { code: 'NOT_FOUND' } }, 404)));
    vi.stubGlobal('fetch', fetchMock);
    show();
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(fetchMock.mock.calls.filter(([u]) => u.endsWith('/report'))).toHaveLength(1);
  });

  it('polls samples while the run is live, then fetches them once more when it ends', async () => {
    vi.useFakeTimers();
    const log: string[] = [];
    let reports = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/samples')) {
          log.push('samples');
          return noSamples();
        }
        const done = reports++ >= 2;
        log.push(done ? 'report:fixed' : 'report:live');
        return json(report(done ? 'fixed' : 'awaiting_approval'));
      }),
    );
    show();
    await act(() => vi.advanceTimersByTimeAsync(7_000));
    expect(log.filter((l) => l === 'samples').length).toBeGreaterThanOrEqual(2);
    await act(() => vi.advanceTimersByTimeAsync(8_000));
    const ended = log.indexOf('report:fixed');
    expect(ended).toBeGreaterThan(-1);
    expect(log.lastIndexOf('samples')).toBeGreaterThan(ended);
    const settled = log.length;
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(log).toHaveLength(settled);
  });
});
