// The single fetch path. Same-origin /api, proxied by next.config.mjs.

const TOKEN_KEY = 'aegis.session';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly body: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

/** A run that does not exist will not appear later, so polling for it stops. */
export const isNotFound = (e: unknown): boolean => e instanceof ApiError && e.status === 404;

export function getToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

function setToken(token: string | null): void {
  try {
    if (token) window.sessionStorage.setItem(TOKEN_KEY, token);
    else window.sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // Storage blocked (private mode): the token lives only for this page view.
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const token = getToken();
  // Sent on reads too, because /api/status decides `session.mine` from it.
  if (token) headers['X-Aegis-Session'] = token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';

  const res = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  if (res.status === 204) return undefined as T;

  let data: Record<string, unknown> = {};
  try {
    data = (await res.json()) as Record<string, unknown>;
  } catch {
    if (res.ok) throw new ApiError(res.status, 'BAD_RESPONSE', 'The server sent an unreadable reply');
  }
  if (!res.ok) {
    const err = (data.error ?? {}) as { code?: string; message?: string };
    throw new ApiError(
      res.status,
      err.code ?? 'HTTP_' + res.status,
      err.message ?? 'The request failed with status ' + res.status,
      data,
    );
  }
  return data as T;
}

export const apiGet = <T>(path: string) => request<T>('GET', path);

/** Get (or refresh) the visitor's session lazily, on the first action. */
export async function ensureSession(): Promise<string> {
  try {
    const { token } = await request<{ token: string; seconds_left: number }>('POST', '/session');
    setToken(token);
    return token;
  } catch (e) {
    // A stale token from an expired session would otherwise block a fresh one.
    if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
      setToken(null);
      const { token } = await request<{ token: string }>('POST', '/session');
      setToken(token);
      return token;
    }
    throw e;
  }
}

/** A mutation. Every one needs the session header, so get one first if missing.
 *  ``renew`` retries once under a fresh session when the old one expired. Only
 *  start, break and reset pass it: an approval must come from the session that
 *  watched the fix, so it is never resent under a new one. */
export async function apiAction<T = { ok: boolean }>(
  path: string,
  body?: unknown,
  { renew = false }: { renew?: boolean } = {},
): Promise<T> {
  if (!getToken()) await ensureSession();
  try {
    return await request<T>('POST', path, body ?? {});
  } catch (e) {
    if (!(renew && e instanceof ApiError && e.code === 'SESSION_EXPIRED')) throw e;
    await ensureSession();
    return request<T>('POST', path, body ?? {});
  }
}

export async function endSession(): Promise<void> {
  await request<void>('DELETE', '/session');
  setToken(null);
}

export function qs(params: Record<string, string | number | null | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== '') p.set(k, String(v));
  const s = p.toString();
  return s ? '?' + s : '';
}
