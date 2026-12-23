import type { Metadata, Viewport } from 'next';
import { Inter, Inter_Tight } from 'next/font/google';

import './globals.css';

// OpenAI Sans and SF Pro are not redistributable, so Inter (body) and Inter
// Tight (display) are the faces we ship; the stacks in globals.css prefer the
// originals where the visitor already has them.
const inter = Inter({ subsets: ['latin'], variable: '--font-inter', display: 'swap' });
const interDisplay = Inter_Tight({
  subsets: ['latin'],
  variable: '--font-inter-display',
  weight: ['600', '700'],
  display: 'swap',
});

export const metadata: Metadata = {
  title: { default: 'Aegis', template: '%s | Aegis' },
  description: 'Break a real app and watch AI agents find the bug, propose a fix and prove it works.',
  icons: { icon: '/favicon.svg' },
};

export const viewport: Viewport = { themeColor: '#f2f4f1', width: 'device-width', initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${interDisplay.variable}`}>
      <body>{children}</body>
    </html>
  );
}
