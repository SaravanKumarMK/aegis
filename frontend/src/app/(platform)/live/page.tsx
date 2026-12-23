import type { Metadata } from 'next';

import { LiveIndex } from './LiveIndex';

export const metadata: Metadata = { title: 'Live' };

export default function LivePage() {
  return <LiveIndex />;
}
