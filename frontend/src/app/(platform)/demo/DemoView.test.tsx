import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { OFFLINE_TEXT } from '@/components/Banners';

import { DemoView } from './DemoView';

vi.mock('@/lib/hooks', () => ({
  useStatus: () => ({ data: undefined, isError: true }),
  useCanAct: () => ({ canAct: false, reason: 'Checking the demo services', status: undefined }),
  useRun: () => ({ data: undefined }),
  useCountdown: (s: number) => s,
}));

describe('demo screen', () => {
  it('says the services are off when the API is unreachable on first load', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <DemoView />
      </QueryClientProvider>,
    );
    expect(screen.getByText(OFFLINE_TEXT)).toBeInTheDocument();
    expect(screen.queryByText('Checking which demo apps are available')).not.toBeInTheDocument();
  });
});
