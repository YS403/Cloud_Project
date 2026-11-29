# Step 9: monitoring (Prometheus + Grafana)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## Where to look

| | Compose | Kubernetes |
|---|---|---|
| Grafana | http://localhost:3001 | `k port-forward svc/grafana 3001:3000`, then http://localhost:3001 |
| Prometheus | http://localhost:9090 | `k port-forward svc/prometheus 9090:9090` |

Viewing the dashboard needs no login (anonymous Viewer). The admin password is `GRAFANA_PASSWORD`
from `.env` (Compose: `admin` if unset; Kubernetes: a random one kept in the `storycloud-secrets` Secret).

## How it works

**Pull, not push.** Every service exposes `/metrics` (agents and orchestrator on port 9100, the
API at `/metrics/`), written with `prometheus_client` in `app/metrics.py`. Prometheus fetches
("scrapes") them every few seconds and stores time series.

**Finding the targets.**
- Compose: a fixed list (`monitoring/prometheus.yml`), plus Docker DNS for scaled services.
- Kubernetes: `monitoring/prometheus-k8s.yml` uses `kubernetes_sd` = Prometheus asks the API
  server for pods and keeps the ones annotated `prometheus.io/scrape: "true"` (port and path from
  `prometheus.io/port` / `prometheus.io/path`). A new agent copy is scraped automatically, which is
  what makes autoscaling visible. It needs read access to pods/nodes: a ServiceAccount + ClusterRole.
- PostgreSQL: CloudNativePG pods export database metrics on 9187 (replication lag, connections).
- Container CPU/RAM: cAdvisor, read through the API server's node proxy.

**Dashboards as code.** `monitoring/make_dashboard.py` generates `grafana/dashboards/storycloud.json`
(26 panels). Grafana loads it at start (provisioning), so the dashboard is in git, not clicked together.

## The panels (what to show in the video)

| Row | Panels |
|---|---|
| At a glance | live agents, running stories, jobs waiting, live readers (WebSockets) |
| Agents (the scaling signal) | live agents by role, queue backlog (the numbers KEDA scales on), jobs per minute, job time p95, model tokens/s, failed / re-queued / stale jobs |
| Story rounds | rounds by result (committed / conflict / guardrail / no votes ...), round time |
| API and readers | requests per second, latency p95 |
| Resources (cAdvisor) | CPU and memory by container |
| Cluster (Kubernetes only) | agent copies by role, pods per node, PostgreSQL replication lag, failover side (reads from a replica, chats re-queued) |

Fix made: the orchestrator's queue gauges came from BOTH orchestrators, so sums doubled them.
Panels (and KEDA) use `max by (queue)` instead.

## Checking it works

```bash
k get pods -l app=prometheus
# all targets: should all be "up"
curl -s http://<prometheus>:9090/api/v1/targets | python3 -m json.tool | grep -c '"health": "up"'
```
On the local cluster (29 Nov): 12 app pods + 3 PostgreSQL + cAdvisor + Prometheus itself, all up.
