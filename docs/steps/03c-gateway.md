# Step 3c: the gateway (nginx reverse proxy and load balancer)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

The app is now at **http://localhost:8080**, and that is the only address. Ports 8000 and 3080 are
gone.

## What changed

| File | Change |
|---|---|
| `gateway/nginx.conf` | New: routing, load balancing, WebSocket upgrade, retries, logging |
| `docker-compose.yml` | New `gateway` service, the ONLY one with `ports:`. `api` and `web` publish nothing. `PUBLIC_WS_BASE` is now empty (same address as the page) |
| `web/app/story/[id]/Story.jsx` | The story text scrolls in its own box and follows new passages |

```
browser ──► localhost:8080 ──► gateway (nginx)
                                 ├── /        ──► web:3000     (Next.js)
                                 ├── /api/... ──► api:8000 x N (round robin, retry on failure)
                                 └── /ws/...  ──► api:8000 x N (WebSocket upgrade, 1 h timeout)
```

## Concepts

**Reverse proxy.** Clients talk to the gateway, and the gateway talks to the services. Clients
never learn the internal addresses. One origin for pages, API and WebSockets means no CORS, and
"the system appears as one unified service" (from the brief).

**Single entry point = smaller attack surface.** Only the gateway publishes a port. The databases,
agents, API and UI aren't reachable from outside at all. TLS (https), rate limiting and auth
checks would all go in this one place later.

**Path-based routing.** `location /api/`, `/ws/` and `/` choose the backend by URL path. A
Kubernetes **Ingress** is exactly this, written as YAML. MicroK8s' ingress add-on even runs nginx.

**Load balancing (round robin).** `upstream api` contains every IP behind the name `api`, and
requests rotate between them (demo part 3). Other strategies: `least_conn` (best for long
WebSockets), or `ip_hash` (sticky sessions; not needed here because the API is stateless).

**Dynamic service discovery.** `resolver 127.0.0.11 valid=5s` with `server api:8000 resolve`: nginx
asks Docker's DNS again every 5 s, so scaling from 2 to 4 copies needs no gateway restart (demo
part 4). Kubernetes Services give one stable virtual IP instead, and kube-proxy load-balances
behind it.

**Failover with retries (passive health checks).** `proxy_next_upstream error timeout http_502
http_503` means that if a copy fails, the *same request* is retried on another one. `max_fails=1
fail_timeout=5s` then skips the dead copy for 5 s. Demo part 5: a copy killed mid-traffic, and
20/20 requests succeeded. *Active* health checks (probing copies in the background) need nginx
Plus. In Kubernetes, readiness probes do that job.

**Safe to retry?** Retrying a GET is always safe. A POST (for example "add idea") retried after
a timeout *could* run twice. nginx by default only retries non-idempotent requests if the
connection failed **before** anything was sent, which is safe. This is a classic distributed
systems subtlety worth a sentence in the report.

**WebSockets through a proxy.** A WebSocket begins as HTTP with `Upgrade: websocket`; nginx must
forward those headers (`proxy_http_version 1.1`, the `Upgrade` and `Connection` headers) or the
handshake fails. Status **101 Switching Protocols** in the gateway log means it worked. The 1 h
read timeout stops idle live connections being cut after nginx's default 60 s.

**When a WebSocket's copy dies.** Retries can't move an open connection. The browser notices the
close, reconnects within 2 s, the gateway sends it to a healthy copy, and the snapshot restores
the state. Recovery happens at the application level, not the proxy level.

**Observability.** The access log prints `request status -> upstream time` for every request, and
the `X-Upstream` response header shows which copy answered. You will want these when something
is slow under load.

## Weak points to discuss

- The gateway itself is now a single point of failure. In Kubernetes the ingress controller runs
  on every node (DaemonSet) behind the node IPs. On Google Cloud we also add a load balancer
  over all nodes ([step 8](08-gcp-terraform.md)).
- Round robin ignores how busy a copy is. With many long-lived WebSockets, `least_conn` spreads
  them more evenly.
- There's no TLS yet (plain http). That's fine on localhost; on Google Cloud, add a certificate at the
  gateway.

## Commands to try

```bash
bash steps/step3c-demo.sh
docker compose up -d --scale api=4 --no-recreate api
docker compose logs -f gateway
curl -i localhost:8080/api/health          # look at X-Upstream
docker compose exec gateway nginx -t       # check the config syntax
docker compose exec gateway nginx -s reload  # apply config edits without downtime
```
