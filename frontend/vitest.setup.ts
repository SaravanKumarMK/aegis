import '@testing-library/jest-dom/vitest';

import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

// Unmount between tests so one test's DOM never satisfies another's query.
afterEach(() => {
  cleanup();
  window.sessionStorage.clear();
});
