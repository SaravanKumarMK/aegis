import Link from 'next/link';

const STATES = [
  { label: 'Healthy', tone: 'var(--healthy)' },
  { label: 'Broken', tone: 'var(--broken)' },
  { label: 'Investigating', tone: 'var(--investigating)' },
  { label: 'Awaiting approval', tone: 'var(--approval)' },
  { label: 'Fixing', tone: 'var(--fixing)' },
  { label: 'Fixed', tone: 'var(--healthy)' },
];

const POINTS = [
  {
    title: 'The bug is random',
    body: 'Each break plants a new fault somewhere in the source. Nobody, including the agents, knows where until the run ends.',
  },
  {
    title: 'Nothing changes without you',
    body: 'The agents explain the cause, show the evidence and the code change, then wait for you to approve or reject it.',
  },
  {
    title: 'Every fix is checked',
    body: 'The service is rebuilt and the app is used again the way a visitor would. If it still fails, the change is rolled back.',
  },
];

export default function Landing() {
  return (
    <div className="mx-auto flex min-h-dvh max-w-6xl flex-col px-4 sm:px-8">
      <header className="flex items-center justify-between py-6">
        <span className="font-[family-name:var(--font-display)] text-xl font-bold tracking-tight">Aegis</span>
        <Link href="/demo" className="link text-sm font-medium">
          Open the demo
        </Link>
      </header>

      <main className="flex flex-1 flex-col justify-center py-12 sm:py-20">
        <h1 className="max-w-4xl text-[2.6rem] sm:text-6xl lg:text-7xl">Break a real app and watch AI agents fix it</h1>
        <p className="mt-6 max-w-2xl text-lg text-muted sm:text-xl">
          Pick a small web app, plant a random bug with one click, then follow a team of AI agents as they find the cause,
          write a fix and ask you to approve it.
        </p>
        <div className="mt-10 flex flex-wrap gap-3">
          <Link href="/demo" className="btn btn-primary">
            Try the demo
          </Link>
          <Link href="/analytics" className="btn btn-quiet">
            See past results
          </Link>
        </div>

        <ol aria-label="What happens in a demo" className="chip-seq mt-16 flex flex-wrap items-center gap-x-2 gap-y-3">
          {STATES.map((s, i) => (
            <li
              key={s.label}
              className="flex items-center gap-2"
              style={{ animationDelay: `${300 + i * 260}ms` }}
            >
              <span
                className="rounded-full px-3.5 py-1.5 text-sm font-medium text-white"
                style={{ background: s.tone }}
              >
                {s.label}
              </span>
              {i < STATES.length - 1 && <span aria-hidden className="h-px w-5 bg-[var(--line)] sm:w-8" />}
            </li>
          ))}
        </ol>
      </main>

      <section aria-label="How it works" className="grid gap-8 border-t border-[var(--line)] py-12 sm:grid-cols-3">
        {POINTS.map((p) => (
          <div key={p.title}>
            <h2 className="text-xl">{p.title}</h2>
            <p className="mt-2 max-w-sm text-muted">{p.body}</p>
          </div>
        ))}
      </section>
    </div>
  );
}
