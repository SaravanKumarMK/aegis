// Liveness for the container HEALTHCHECK. App routes take precedence over the
// /api rewrite, so this one path is answered here, not by the backend.
export const dynamic = 'force-static';

export function GET() {
  return Response.json({ ok: true });
}
