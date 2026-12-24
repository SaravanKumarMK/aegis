'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';

import { cx } from '@/lib/format';

import { Banners } from './Banners';
import { StatusStrip } from './StatusStrip';

const NAV = [
  { href: '/demo', label: 'Demo' },
  { href: '/live', label: 'Live' },
  { href: '/analytics', label: 'Analytics' },
  { href: '/logs', label: 'Logs' },
];

export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? '';
  return (
    <div className="flex min-h-dvh flex-col">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-10 focus:bg-white focus:p-2">
        Skip to content
      </a>
      <header className="border-b border-[var(--line)] bg-[var(--paper)]">
        <nav aria-label="Main" className="mx-auto flex max-w-6xl flex-wrap items-center gap-1 px-4 py-3 sm:gap-2 sm:px-8">
          <Link href="/" className="mr-auto font-[family-name:var(--font-display)] text-lg font-bold tracking-tight">
            Aegis
          </Link>
          {NAV.map((n) => {
            const active = pathname === n.href || pathname.startsWith(n.href + '/');
            return (
              <Link
                key={n.href}
                href={n.href}
                aria-current={active ? 'page' : undefined}
                className={cx(
                  'rounded-full px-3 py-2 text-sm font-medium sm:px-4',
                  active ? 'bg-[var(--ink)] text-[var(--paper)]' : 'text-muted hover:text-[var(--ink)]',
                )}
              >
                {n.label}
              </Link>
            );
          })}
        </nav>
      </header>
      <StatusStrip />
      <main id="main" className="mx-auto w-full max-w-6xl flex-1 px-4 pb-20 pt-8 sm:px-8">
        <div className="mb-6 empty:mb-0">
          <Banners />
        </div>
        {children}
      </main>
    </div>
  );
}
