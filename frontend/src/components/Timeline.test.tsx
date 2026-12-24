import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { event } from '@/test/fixtures';

import { Timeline } from './Timeline';

describe('agent timeline', () => {
  it('renders model waits as "Waiting for the model" with the reason', () => {
    render(
      <Timeline
        status="investigating"
        events={[
          event(1, { agent: 'detect', title: 'Probe failed', message: 'Casting a vote returned 500' }),
          event(2, { agent: 'investigate', kind: 'model_wait', title: 'model_wait', message: 'Rate limited, retrying in 8 s' }),
        ]}
      />,
    );
    expect(screen.getByText('Waiting for the model')).toBeInTheDocument();
    expect(screen.getByText('Rate limited, retrying in 8 s')).toBeInTheDocument();
    expect(screen.queryByText('model_wait')).not.toBeInTheDocument();
  });

  it('shows all seven agents in order and marks progress', () => {
    render(<Timeline status="investigating" events={[event(1, { agent: 'detect' }), event(2, { agent: 'investigate' })]} />);
    const headings = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent?.split(',')[0]);
    expect(headings).toEqual(['Detect', 'Investigate', 'Diagnose', 'Fix', 'Test', 'Approve', 'Apply and verify']);
    expect(screen.getByTestId('stage-1')).toHaveAttribute('data-state', 'done');
    expect(screen.getByTestId('stage-2')).toHaveAttribute('data-state', 'active');
    expect(screen.getByTestId('stage-3')).toHaveAttribute('data-state', 'pending');
  });

  it('puts verify events under Apply and verify and explains reasoning', () => {
    render(
      <Timeline status="verifying" events={[event(1, { agent: 'verify', kind: 'thought', title: 'Checking', message: 'The probe passes again' })]} />,
    );
    const apply = screen.getByTestId('stage-7');
    expect(within(apply).getByText('The probe passes again')).toBeInTheDocument();
    expect(within(apply).getByText('Why:')).toBeInTheDocument();
  });

  it('asks for a decision while awaiting approval', () => {
    render(<Timeline status="awaiting_approval" events={[event(1, { agent: 'test' })]} />);
    expect(screen.getByTestId('stage-6')).toHaveAttribute('data-state', 'active');
    expect(screen.getByText(/Waiting for you to approve or reject/)).toBeInTheDocument();
  });

  it.each(['rejected', 'cancelled', 'failed'] as const)('marks where a %s run stopped instead of ticking it', (status) => {
    render(<Timeline status={status} events={[event(1, { agent: 'test' }), event(2, { agent: 'approve' })]} />);
    const stage = screen.getByTestId('stage-6');
    expect(stage).toHaveAttribute('data-state', 'failed');
    expect(within(stage).getByText(', stopped here')).toBeInTheDocument();
  });

  it('files a stopped-run event under the stage that was running', () => {
    render(
      <Timeline
        status="failed"
        events={[
          event(1, { agent: 'detect' }),
          event(2, { agent: 'test', title: 'Reproducing' }),
          event(3, { agent: 'system', kind: 'error', title: 'The run stopped', message: 'The demo services stopped answering' }),
        ]}
      />,
    );
    const test = screen.getByTestId('stage-5');
    expect(within(test).getByText('The run stopped')).toBeInTheDocument();
    expect(test).toHaveAttribute('data-state', 'failed');
  });

  it('ticks the stages of a fixed run', () => {
    render(<Timeline status="fixed" events={[event(1, { agent: 'verify' })]} />);
    expect(screen.getByTestId('stage-7')).toHaveAttribute('data-state', 'done');
  });

  it('does not fade the text of stages not yet started', () => {
    render(<Timeline status="investigating" events={[event(1, { agent: 'investigate' })]} />);
    expect(screen.getByTestId('stage-3').querySelector('.opacity-60')).toBeNull();
  });
});
