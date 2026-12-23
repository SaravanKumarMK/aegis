import { describe, expect, it } from 'vitest';

import { statusWord, stripView } from './strip';

describe('status strip mapping', () => {
  it('maps every API strip value to exactly the owner-specified label', () => {
    expect(
      (['healthy', 'broken', 'investigating', 'awaiting_approval', 'fixing', 'fixed', 'failed', 'idle'] as const).map(
        (s) => stripView(s).label,
      ),
    ).toEqual(['Healthy', 'Broken', 'Investigating', 'Awaiting approval', 'Fixing', 'Fixed', 'Failed', 'No demo running']);
  });

  it('falls back to idle for unknown or missing values rather than inventing a state', () => {
    expect(stripView('something_new').label).toBe('No demo running');
    expect(stripView(null).label).toBe('No demo running');
  });

  it('gives each run status a plain word', () => {
    expect(statusWord('verifying')).toBe('Fixing');
    expect(statusWord('diagnosing')).toBe('Investigating');
    expect(statusWord('rejected')).toBe('Rejected');
  });
});
