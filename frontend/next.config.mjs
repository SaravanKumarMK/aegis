// The browser only ever calls same-origin /api, so there is no API origin baked
// into the bundle and no CORS to configure. The proxy target is read when the
// config loads (build time on Vercel), so set AEGIS_API_URL in the project
// settings, not only at runtime.
const apiUrl = (process.env.AEGIS_API_URL || 'http://localhost:8300').replace(/\/+$/, '');

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // standalone is a self-hosting mode used only by the Dockerfile; Vercel builds
  // its own output and never reads .next/standalone.
  output: process.env.BUILD_STANDALONE === '1' ? 'standalone' : undefined,
  poweredByHeader: false,
  // A green build must mean lint and types passed.
  eslint: { ignoreDuringBuilds: false },
  typescript: { ignoreBuildErrors: false },
  async rewrites() {
    return [{ source: '/api/:path*', destination: `${apiUrl}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          { key: 'X-Content-Type-Options', value: 'nosniff' },
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
          { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()' },
        ],
      },
    ];
  },
};
export default nextConfig;
