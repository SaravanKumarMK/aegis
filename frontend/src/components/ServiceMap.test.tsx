import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { status } from '@/test/fixtures';

import { ServiceMap } from './ServiceMap';

const services = status().testbeds[0]!.services;
const dot = () => screen.getByTestId('svc-vote').querySelector('span[aria-hidden]')!;

describe('service map dots', () => {
  it('stays neutral when no live state is known', () => {
    render(<ServiceMap testbedId="voting" services={services} />);
    expect(dot().className).toContain('bg-[var(--idle)]');
  });

  it('turns green only for a service reported running', () => {
    render(<ServiceMap testbedId="voting" services={services} states={[{ name: 'vote', state: 'running', health: 'healthy', restarts: 0 }]} />);
    expect(dot().className).toContain('bg-[var(--healthy)]');
  });
});
