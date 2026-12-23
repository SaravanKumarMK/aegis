import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DemoView } from '@/app/(platform)/demo/DemoView';
import { status } from '@/test/fixtures';

import { BannersView, BusyBanner, OFFLINE_TEXT } from './Banners';

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => '/demo' }));

afterEach(() => vi.useRealTimers());

describe('offline banner', () => {
  it('shows the exact owner wording and never mentions a laptop or local', () => {
    render(<BannersView status={status({ services_online: false })} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(OFFLINE_TEXT);
    expect(OFFLINE_TEXT).toBe('Aegis works only while its demo services are turned on. They are off right now.');
    expect(alert.textContent).not.toMatch(/laptop|local/i);
  });

  it('disables actions on the Demo screen while the services are off', () => {
    const qc = new QueryClient();
    qc.setQueryData(['status'], status({ services_online: false }));
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    render(
      <QueryClientProvider client={qc}>
        <DemoView />
      </QueryClientProvider>,
    );
    expect(screen.getByRole('button', { name: /start the voting app/i })).toBeDisabled();
  });

  it('shows nothing when online and the demo is free', () => {
    const { container } = render(<BannersView status={status()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('busy banner', () => {
  it('appears when another visitor holds the session', () => {
    render(<BannersView status={status({ session: { held: true, mine: false, seconds_left: 312 } })} />);
    expect(screen.getByText('Someone is running a demo')).toBeInTheDocument();
    expect(screen.getByText('5:12')).toBeInTheDocument();
  });

  it('is not shown to the visitor who holds the session', () => {
    const { container } = render(<BannersView status={status({ session: { held: true, mine: true, seconds_left: 312 } })} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('counts down every second and stops at zero', () => {
    vi.useFakeTimers();
    render(<BusyBanner secondsLeft={3} />);
    expect(screen.getByText('0:03')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(2000));
    expect(screen.getByText('0:01')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(5000));
    expect(screen.getByText('0:00')).toBeInTheDocument();
  });
});
