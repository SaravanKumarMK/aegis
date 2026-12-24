import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useRun, useRunEvents } from './hooks';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const notFound = () => json({ error: { code: 'NOT_FOUND', message: 'No such run' } }, 404);

afterEach(() => {
  vi.useRealTimers();
});

describe('run polling', () => {
  it('clears the previous run status when the run id changes', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) =>
        url.includes('run_a') ? Promise.resolve(json({ events: [], status: 'investigating', strip: 'investigating' })) : new Promise(() => {}),
      ),
    );
    const { result, rerender, unmount } = renderHook(({ id }) => useRunEvents(id), { initialProps: { id: 'run_a' } });
    await waitFor(() => expect(result.current.status).toBe('investigating'));
    rerender({ id: 'run_b' });
    expect(result.current.status).toBeNull();
    expect(result.current.strip).toBeNull();
    unmount();
  });

  it('stops polling events for a run that does not exist', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => notFound());
    vi.stubGlobal('fetch', fetchMock);
    const { unmount } = renderHook(() => useRunEvents('run_x'));
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    unmount();
  });

  it('stops polling the run detail on 404', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => notFound());
    vi.stubGlobal('fetch', fetchMock);
    const client = new QueryClient();
    const { unmount } = renderHook(() => useRun('run_x'), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    unmount();
  });
});
