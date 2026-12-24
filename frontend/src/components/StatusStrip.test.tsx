import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { Status } from '@/lib/types';
import { status } from '@/test/fixtures';

import { StatusStrip } from './StatusStrip';

const q = vi.hoisted(() => ({ value: { data: undefined, isError: false } as { data: Status | undefined; isError: boolean } }));
vi.mock('@/lib/hooks', () => ({ useStatus: () => q.value }));
vi.mock('next/navigation', () => ({ usePathname: () => '/demo' }));

describe('status strip', () => {
  it('says unknown when polling fails after a good poll, not the stale state', () => {
    q.value = { data: status({ strip: 'investigating' }), isError: true };
    render(<StatusStrip />);
    expect(screen.getByText('Unknown')).toBeInTheDocument();
  });

  it('shows the live state while polling works', () => {
    q.value = { data: status({ strip: 'investigating' }), isError: false };
    render(<StatusStrip />);
    expect(screen.queryByText('Unknown')).not.toBeInTheDocument();
  });
});
