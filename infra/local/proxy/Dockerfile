# The Aegis proxy: nginx with its config baked in (no host bind mounts, so
# CRLF checkouts and Windows volume paths cannot break it).
FROM nginx:1.31-alpine
COPY infra/local/proxy/nginx.conf /etc/nginx/nginx.conf
COPY infra/local/proxy/off.html /usr/share/nginx/html/_off.html
# Validate at build time, then drop the root-owned pid and temp dirs it leaves.
RUN nginx -t && rm -rf /tmp/*
USER nginx
EXPOSE 8090
