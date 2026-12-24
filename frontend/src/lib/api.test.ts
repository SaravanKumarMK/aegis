import { describe, expect, it, vi } from 'vitest';

import { apiAction, ApiError } from './api';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe('apiAction', () => {
  it('gets a fresh session and retries once when the session has expired', async () => {
    window.sessionStorage.setItem('aegis.session', 'tok_old');
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({ error: { code: 'SESSION_EXPIRED', message: 'Your session has ended' } }, 401))
      .mockResolvedValueOnce(json({ token: 'tok_new', seconds_left: 600 }))
      .mockResolvedValueOnce(json({ run_id: 'run_9' }, 202));
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiAction<{ run_id: string }>('/demo/break', undefined, { renew: true })).resolves.toEqual({ run_id: 'run_9' });
    expect(fetchMock.mock.calls.map((c) => c[0])).toEqual(['/api/demo/break', '/api/session', '/api/demo/break']);
    const retry = fetchMock.mock.calls[2]![1] as RequestInit;
    expect((retry.headers as Record<string, string>)['X-Aegis-Session']).toBe('tok_new');
  });

  it('never resends an approval under a new session', async () => {
    window.sessionStorage.setItem('aegis.session', 'tok_old');
    const fetchMock = vi
      .fn()
      .mockResolvedValue(json({ error: { code: 'SESSION_EXPIRED', message: 'Your session has ended' } }, 401));
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiAction('/runs/run_1/approve')).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('does not retry other errors', async () => {
    window.sessionStorage.setItem('aegis.session', 'tok_old');
    const fetchMock = vi.fn().mockResolvedValue(json({ error: { code: 'BUSY', message: 'Busy' } }, 409));
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiAction('/demo/reset', undefined, { renew: true })).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
