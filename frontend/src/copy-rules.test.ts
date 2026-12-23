// The owner's copy rules, enforced over every component and page source.
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

import { describe, expect, it } from 'vitest';

// jsdom makes import.meta.url non-file; vitest runs from frontend/.
const SRC = join(process.cwd(), 'src');

function tsxFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = join(dir, d.name);
    return d.isDirectory() ? tsxFiles(p) : d.name.endsWith('.tsx') && !d.name.endsWith('.test.tsx') ? [p] : [];
  });
}

const files = tsxFiles(SRC).map((p) => ({ path: relative(SRC, p), text: readFileSync(p, 'utf8') }));

/** Text content of every <h1>..<h6>, with nested tags and {expressions} removed. */
function headings(text: string): string[] {
  return [...text.matchAll(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/g)].map((m) =>
    m[2]!.replace(/<[^>]+>/g, '').replace(/\{[^{}]*\}/g, '').replace(/\s+/g, ' ').trim(),
  );
}

describe('copy rules', () => {
  it('finds the sources it is meant to check', () => {
    expect(files.length).toBeGreaterThan(15);
  });

  it.each(files.map((f) => [f.path, f.text]))('%s has no em dashes', (_p, text) => {
    expect(text).not.toMatch(/\u2014|&mdash;|&#8212;|\\u2014/);
  });

  it.each(files.map((f) => [f.path, f.text]))('%s has no headings ending in a full stop or joined by dots', (_p, text) => {
    for (const h of headings(text)) {
      expect(h, `heading "${h}"`).not.toMatch(/\.\s*$/);
      expect(h, `heading "${h}"`).not.toMatch(/\u00b7|\u2022/);
    }
  });

  it('catches the patterns it claims to', () => {
    expect(headings('<h2 className="x">Done.</h2>')).toEqual(['Done.']);
    expect(headings('<h1>Run on the {name}</h1>')).toEqual(['Run on the']);
  });
});
