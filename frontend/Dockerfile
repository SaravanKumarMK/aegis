# syntax=docker/dockerfile:1.7
# Aegis web. Uses Next.js standalone output so the runtime layer ships only the
# server bundle and its traced dependencies, not the whole node_modules tree.

# ---------- deps -------------------------------------------------------------
FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund

# ---------- builder ----------------------------------------------------------
FROM node:22-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .

# next.config.mjs reads AEGIS_API_URL when the build loads it, so the /api
# proxy target is fixed at build time. standalone output is opted into here only.
ARG BUILD_STANDALONE=1
ARG AEGIS_API_URL=http://api:8000
ENV BUILD_STANDALONE=$BUILD_STANDALONE \
    AEGIS_API_URL=$AEGIS_API_URL \
    NEXT_TELEMETRY_DISABLED=1

RUN npm run build

# ---------- runtime ----------------------------------------------------------
FROM node:22-alpine AS runtime
WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# node:alpine already provides an unprivileged `node` user (uid 1000).
# The runtime ships no package manager. Next.js standalone output bundles
# everything server.js needs, and npm itself is never invoked here - but the
# node base image carries npm's own bundled dependencies, and those carry CVEs
# that fail the image scan even though no application code can reach them.
# Removing the installer removes the finding and shrinks the attack surface,
# rather than suppressing a genuine HIGH.
RUN rm -rf /usr/local/lib/node_modules/npm            /usr/local/bin/npm /usr/local/bin/npx            /usr/local/lib/node_modules/corepack            /usr/local/bin/corepack     && node --version

COPY --from=builder --chown=node:node /app/public ./public
COPY --from=builder --chown=node:node /app/.next/standalone ./
COPY --from=builder --chown=node:node /app/.next/static ./.next/static

USER node
EXPOSE 3000

HEALTHCHECK --interval=20s --timeout=4s --start-period=20s --retries=5 \
  CMD wget -qO- http://127.0.0.1:3000/api/healthz || exit 1

CMD ["node", "server.js"]
