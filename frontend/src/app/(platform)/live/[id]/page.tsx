import type { Metadata } from 'next';

import { LiveRun } from '@/components/LiveRun';

export const metadata: Metadata = { title: 'Live' };

export default async function LiveRunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <LiveRun id={id} />;
}
