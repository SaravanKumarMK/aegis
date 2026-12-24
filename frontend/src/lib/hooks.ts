'use client';

import { useQuery, type Query } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';

import { apiGet, isNotFound, qs } from './api';
import type { EventsResponse, RunDetail, RunEvent, RunStatus, Status, Strip } from './types';
import { TERMINAL } from './types';

/** Poll interval that doubles per consecutive failure, capped at 30 s. */
export function backoff(baseMs: number, failures: number): number {
  return Math.min(baseMs * 2 ** failures, 30_000);
}

const interval =
  (base: number) =>
  // react-query pauses intervals while the tab is hidden (refetchIntervalInBackground is false).
  <T,>(q: Query<T, Error, T, readonly unknown[]>) =>
    backoff(base, q.state.fetchFailureCount);

export function useStatus() {
  return useQuery({
    queryKey: ['status'],
    queryFn: () => apiGet<Status>('/status'),
    refetchInterval: interval(3000),
    retry: 0,
  });
}

/** What the visitor may do right now. Reading screens stay usable regardless. */
export function useCanAct(): { canAct: boolean; reason: string | null; status: Status | undefined } {
  const { data } = useStatus();
  if (!data) return { canAct: false, reason: 'Checking the demo services', status: data };
  if (!data.services_online) return { canAct: false, reason: 'The demo services are off right now', status: data };
  if (data.session.held && !data.session.mine)
    return { canAct: false, reason: 'Someone else is running a demo', status: data };
  return { canAct: true, reason: null, status: data };
}

export function useRun(id: string) {
  return useQuery({
    queryKey: ['run', id],
    queryFn: () => apiGet<RunDetail>(`/runs/${encodeURIComponent(id)}`),
    enabled: id !== '',
    refetchInterval: (q) =>
      (q.state.data && TERMINAL.has(q.state.data.status)) || isNotFound(q.state.error) ? false : backoff(3000, q.state.fetchFailureCount),
    retry: 0,
  });
}

/**
 * Incremental event feed for one run: polls `after=<last seq>` every 1.5 s,
 * pauses while the tab is hidden, backs off on errors, stops once terminal.
 */
export function useRunEvents(id: string) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [strip, setStrip] = useState<Strip | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const last = useRef(0);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    last.current = 0;
    setEvents([]);
    // Nothing from the previous run may leak into this one.
    setStatus(null);
    setStrip(null);
    setError(null);

    const tick = async () => {
      if (!alive) return;
      if (document.visibilityState === 'hidden') {
        timer = setTimeout(tick, 1500);
        return;
      }
      try {
        const res = await apiGet<EventsResponse>(`/runs/${encodeURIComponent(id)}/events${qs({ after: last.current })}`);
        if (!alive) return;
        failures = 0;
        setError(null);
        const fresh = res.events.filter((e) => e.seq > last.current);
        if (fresh.length) {
          last.current = fresh[fresh.length - 1]!.seq;
          setEvents((prev) => [...prev, ...fresh]);
        }
        setStatus(res.status);
        setStrip(res.strip);
        if (TERMINAL.has(res.status)) return;
      } catch (e) {
        if (!alive) return;
        failures += 1;
        setError(e as Error);
        if (isNotFound(e)) return;
      }
      timer = setTimeout(tick, backoff(1500, failures));
    };
    void tick();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [id]);

  return { events, status, strip, error };
}

/** Counts down locally between polls; re-syncs whenever the server value changes. */
export function useCountdown(seconds: number | null | undefined): number {
  const [left, setLeft] = useState(seconds ?? 0);
  useEffect(() => {
    setLeft(seconds ?? 0);
    if (!seconds) return;
    const started = Date.now();
    const t = setInterval(() => setLeft(Math.max(0, seconds - Math.floor((Date.now() - started) / 1000))), 1000);
    return () => clearInterval(t);
  }, [seconds]);
  return left;
}
