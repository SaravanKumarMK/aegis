'use client';

import { useId, useState } from 'react';

export const TERMS = {
  probe: 'An automated check that uses the app like a visitor would',
  confidence: 'How sure the agents are, based on how much evidence agrees',
  evidence: 'Log lines, metrics or code the agents point to as proof',
  diff: 'The exact lines of code the fix removes (red) and adds (green)',
  rollback: 'Putting the code back the way it was if the fix does not work',
  mttd: 'Mean time to detect: how long after the break the agents noticed it',
  mttr: 'Mean time to fix: from the break until the app works again',
  model: 'The AI language model the agents use to read code and reason',
} as const;

/** A word with a short explanation on hover, focus or tap. Escape hides it (WCAG 1.4.13). */
export function Term({ name, children }: { name: keyof typeof TERMS; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <span className="relative inline-block">
      <button
        type="button"
        aria-describedby={id}
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => e.key === 'Escape' && setOpen(false)}
        className="cursor-help underline decoration-dotted decoration-1 underline-offset-4"
      >
        {children}
      </button>
      <span
        id={id}
        role="tooltip"
        // Closed it is screen-reader text only; sizing classes would override sr-only and widen the page.
        className={
          open
            ? 'absolute bottom-full left-0 z-20 mb-2 block w-64 max-w-[80vw] rounded-lg bg-[var(--ink)] px-3 py-2 text-left text-sm font-normal leading-snug text-white shadow-lg'
            : 'sr-only'
        }
      >
        {TERMS[name]}
      </span>
    </span>
  );
}
