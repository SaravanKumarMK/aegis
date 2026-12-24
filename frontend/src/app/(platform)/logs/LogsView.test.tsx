import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { Rows } from './LogsView';

const base = { isPending: false, hasNextPage: false, isFetchingNextPage: false, fetchNextPage: () => undefined };

describe('log rows', () => {
  it('keeps loaded rows when a refetch fails', () => {
    // A refetch error: isError is true but data is still there.
    const res = { ...base, isError: true, isLoadingError: false };
    render(
      <Rows res={res} count={1} empty="Nothing">
        <li>Probe failed</li>
      </Rows>,
    );
    expect(screen.getByText('Probe failed')).toBeInTheDocument();
    expect(screen.queryByText(/could not be loaded/)).not.toBeInTheDocument();
  });

  it('explains the failure when nothing has loaded yet', () => {
    render(
      <Rows res={{ ...base, isLoadingError: true }} count={0} empty="Nothing">
        {null}
      </Rows>,
    );
    expect(screen.getByText(/The log could not be loaded/)).toBeInTheDocument();
  });
});
