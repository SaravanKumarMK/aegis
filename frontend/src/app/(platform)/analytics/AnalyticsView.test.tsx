import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { analytics } from '@/test/fixtures';

import { AnalyticsPage, AnalyticsView } from './AnalyticsView';

vi.mock('@/components/LazyCharts', () => ({ GroupedBars: () => <div data-testid="chart" />, SamplesChart: () => null }));

describe('analytics empty states', () => {
  it('explains why the whole screen is empty and what to do', () => {
    render(<AnalyticsView data={analytics()} />);
    expect(screen.getByText('No runs yet. Break an app on the Demo screen to see results here')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Go to the demo' })).toHaveAttribute('href', '/demo');
    expect(screen.queryByTestId('chart')).not.toBeInTheDocument();
  });

  it('gives a reason for each empty chart and hides the chart itself', () => {
    render(
      <AnalyticsView
        data={analytics({ totals: { runs: 1, fixed: 0, failed: 0, rejected: 0, fix_rate: 0, mttd_s: null, mttr_s: null } })}
      />,
    );
    expect(screen.getByText('No faults have been recorded yet')).toBeInTheDocument();
    expect(screen.getByText('No stage has finished yet, so there are no timings')).toBeInTheDocument();
    expect(screen.queryByTestId('chart')).not.toBeInTheDocument();
  });

  it('shows each chart with its takeaway when there is data', () => {
    render(
      <AnalyticsView
        data={analytics({
          totals: { runs: 2, fixed: 1, failed: 1, rejected: 0, fix_rate: 0.5, mttd_s: 10, mttr_s: 100 },
          by_fault: [{ fault_type: 'wrong_port', broken: 2, fixed: 1 }],
          by_testbed: [{ testbed_id: 'voting', runs: 2, fixed: 1 }],
        })}
      />,
    );
    expect(screen.getAllByTestId('chart')).toHaveLength(2);
    expect(screen.getByText('Wrong port faults are the hardest so far: 1 of 2 fixed')).toBeInTheDocument();
    expect(screen.getByText('All runs so far used the Voting app, and 1 of 2 were fixed')).toBeInTheDocument();
  });
});

describe('analytics refetch', () => {
  it('keeps the loaded numbers when a later refetch fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(new Response(JSON.stringify(analytics()), { status: 200 }))
        .mockResolvedValue(new Response('{}', { status: 500 })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AnalyticsPage />
      </QueryClientProvider>,
    );
    const empty = 'No runs yet. Break an app on the Demo screen to see results here';
    expect(await screen.findByText(empty)).toBeInTheDocument();
    await act(() => client.refetchQueries({ queryKey: ['analytics'] }));
    expect(screen.getByText(empty)).toBeInTheDocument();
    expect(screen.queryByText(/Analytics could not be loaded/)).not.toBeInTheDocument();
  });
});
