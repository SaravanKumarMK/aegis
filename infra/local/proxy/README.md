# Aegis proxy

nginx in front of everything a visitor or the cloud API reaches through the
single ngrok endpoint (port 8090):

| Path | Upstream | Notes |
|---|---|---|
| `/app/` | `tb-app:8080` (path passed as is) | both testbeds serve under `/app`; `sub_filter` rewrites the vote page's hard-coded `/` links |
| `/results/` | `tb-results:8080` (prefix stripped) | voting results; `sub_filter` rewrites `<base>` and the stylesheet link |
| `/socket.io/` | `tb-results:8080` | the results page's live feed (polling and websocket) |
| `/agent/` | `testbed-agent:8002` (prefix stripped) | signed requests only; the agent verifies the agent-local path `/v1/...` |

Upstreams are nginx variables resolved per request by Docker's DNS
(`resolver 127.0.0.11`), so the proxy starts while no testbed runs and shows
`off.html` (HTTP 502) instead. The config is baked into the image
(`Dockerfile`, build context = repo root) rather than bind-mounted, so a CRLF
checkout or a Windows path cannot break it. It runs as the `nginx` user.

Build: `docker build -f infra/local/proxy/Dockerfile -t aegis-proxy .`
(`Dockerfile.dockerignore` keeps the context to the two files it needs).
