import Link from 'next/link';

export default function NotFound() {
  return (
    <main className="mx-auto max-w-3xl px-4 py-24 sm:px-8">
      <h1 className="text-4xl">This page does not exist</h1>
      <p className="mt-3 text-lg text-muted">The address may be mistyped, or the run it pointed to was cleared.</p>
      <Link href="/demo" className="btn btn-primary mt-8">
        Go to the demo
      </Link>
    </main>
  );
}
