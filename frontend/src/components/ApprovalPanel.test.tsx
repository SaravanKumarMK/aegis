import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { run } from '@/test/fixtures';

import { ApprovalPanel } from './ApprovalPanel';

function setup(canAct = true) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 202 }));
  vi.stubGlobal('fetch', fetchMock);
  window.sessionStorage.setItem('aegis.session', 'tok_123');
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ApprovalPanel run={run()} canAct={canAct} reason={canAct ? null : 'Someone else is running a demo'} />
    </QueryClientProvider>,
  );
  return fetchMock;
}

describe('approve and reject', () => {
  it('shows cause, explanation, confidence, evidence and the diff before any decision', () => {
    setup();
    expect(screen.getByText('The worker reads the wrong queue name')).toBeInTheDocument();
    expect(screen.getByText('Votes wait in a queue the worker never reads.')).toBeInTheDocument();
    expect(screen.getByText('High')).toBeInTheDocument();
    expect(screen.getByText('Worker logs show no votes processed')).toBeInTheDocument();
    expect(screen.getByText('+good')).toBeInTheDocument();
  });

  it.each([
    ['Approve fix', 'approve'],
    ['Reject fix', 'reject'],
  ])('%s posts to the right endpoint with the session header', async (label, action) => {
    const fetchMock = setup();
    fireEvent.click(screen.getByRole('button', { name: label }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`/api/runs/run_1/${action}`);
    expect(init.method).toBe('POST');
    expect((init.headers as Record<string, string>)['X-Aegis-Session']).toBe('tok_123');
    expect(await screen.findByRole('status')).toHaveTextContent(action === 'approve' ? 'Approved' : 'Rejected');
  });

  it('cannot be used by a visitor who does not hold the demo', () => {
    const fetchMock = setup(false);
    expect(screen.getByRole('button', { name: 'Approve fix' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reject fix' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Approve fix' }));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the server message when the decision is refused', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ error: { code: 'CONFLICT', message: 'This run is no longer waiting' } }), { status: 409 })),
    );
    window.sessionStorage.setItem('aegis.session', 'tok_123');
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ApprovalPanel run={run()} canAct reason={null} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Approve fix' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This run is no longer waiting');
  });
});
