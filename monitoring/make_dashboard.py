"""Builds grafana/dashboards/storycloud.json (run: python monitoring/make_dashboard.py).
Writing panels as Python keeps the dashboard readable and reviewable; Grafana loads the JSON.
Every query uses our own storycloud_* metrics or the standard cAdvisor ones, so the SAME
dashboard works on Docker Compose and on Kubernetes."""
import json
import pathlib

DS = {"type": "prometheus", "uid": "prometheus"}
panels, y = [], 0


def target(expr, legend):
    return {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": chr(65 + len(legend) % 26)}


def stat(title, expr, x, w=6, unit="short"):
    panels.append({"type": "stat", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": 4},
                   "targets": [target(expr, title)],
                   "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "fixed", "fixedColor": "blue"}}},
                   "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "area"}})


def graph(title, queries, x, w=12, unit="short", stack=False, desc=""):
    panels.append({"type": "timeseries", "title": title, "description": desc, "datasource": DS,
                   "gridPos": {"x": x, "y": y, "w": w, "h": 8},
                   "targets": [dict(target(e, l), refId=chr(65 + i)) for i, (e, l) in enumerate(queries)],
                   "fieldConfig": {"defaults": {"unit": unit, "custom": {
                       "fillOpacity": 25 if stack else 8, "lineWidth": 2, "showPoints": "never",
                       "stacking": {"mode": "normal" if stack else "none"}}}},
                   "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}})


def row(title):
    global y
    panels.append({"type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}})
    y += 1


# The system gauges (queues, live agents, stories) come from EVERY orchestrator, and there are two:
# take max() per series first, or each number is counted twice.
row("At a glance")
stat("Live agents", "sum(max by (role) (storycloud_agents_alive))", 0)
stat("Running stories", 'max(storycloud_stories{status="running"}) or vector(0)', 6)
stat("Jobs waiting", "sum(max by (queue) (storycloud_queue_waiting)) or vector(0)", 12)
stat("Live readers (WebSockets)", "sum(storycloud_websockets_open) or vector(0)", 18)
y += 4

row("Agents: who is alive, what is waiting (the scaling signal)")
graph("Live agents by role", [("max by (role) (storycloud_agents_alive)", "{{role}}")], 0, stack=True,
      desc="From the agents' Redis heartbeats (10 s expiry). Kill a pod and watch its role drop.")
graph("Queue backlog", [("max by (queue) (storycloud_queue_waiting)", "waiting {{queue}}"),
                        ("max by (queue) (storycloud_queue_in_progress)", "in progress {{queue}}")], 12,
      desc="waiting = no agent has taken it yet. A growing backlog means that role needs more agents.")
y += 8
graph("Jobs per minute by role", [('sum by (role) (rate(storycloud_agent_jobs_total{outcome="ok"}[2m])) * 60', "{{role}}")],
      0, stack=True)
graph("Job time p95 (mostly the model call)",
      [("histogram_quantile(0.95, sum by (le, role) (rate(storycloud_agent_job_seconds_bucket[5m])))", "{{role}}")],
      12, unit="s")
y += 8
graph("Model speed (tokens / second, 5 min average)",
      [("sum by (role) (rate(storycloud_agent_tokens_total[5m])) / sum by (role) (rate(storycloud_agent_generation_seconds_total[5m]))",
        "{{role}}")], 0,
      desc="Tokens generated / time spent generating, over the last 5 minutes. Empty when the agents are idle.")
graph("Failed, re-queued and stale jobs",
      [('sum by (outcome) (increase(storycloud_agent_jobs_total{outcome!="ok"}[5m]))', "{{outcome}}")], 12,
      desc="stale = the story moved on, the agent skipped the job. re-queued = model server unreachable.")
y += 8

row("Story rounds: consensus and consistency")
graph("Rounds by result (per 10 min)", [("sum by (result) (increase(storycloud_rounds_total[10m]))", "{{result}}")],
      0, stack=True,
      desc="conflict = optimistic concurrency: another commit got there first, so this round was rejected.")
graph("Round time", [("histogram_quantile(0.5, sum by (le) (rate(storycloud_round_seconds_bucket[10m])))", "p50"),
                     ("histogram_quantile(0.95, sum by (le) (rate(storycloud_round_seconds_bucket[10m])))", "p95")],
      12, unit="s")
y += 8

row("API and readers")
graph("API requests / second (excluding health checks)",
      [('sum by (route) (rate(storycloud_http_requests_total{route!="/api/health"}[1m]))', "{{route}}")], 0,
      desc="/api/health is the probes asking 'are you alive?' every few seconds: left out so real traffic shows.")
graph("API latency p95",
      [('histogram_quantile(0.95, sum by (le, route) (rate(storycloud_http_request_seconds_bucket{route!="/api/health"}[2m])))', "{{route}}")],
      12, unit="s")
y += 8

row("Resources (cAdvisor, from the kubelet on Kubernetes)")
graph("CPU by container (cores)",
      [('sum by (container) (rate(container_cpu_usage_seconds_total{container!="", container!="POD"}[1m]))', "{{container}}")],
      0, stack=True)
graph("Memory by container",
      [('sum by (container) (container_memory_working_set_bytes{container!="", container!="POD"})', "{{container}}")],
      12, unit="bytes", stack=True)
y += 8

row("Cluster: autoscaling, spread over nodes, database replication (Kubernetes only)")
graph("Agent copies by role (KEDA scales these)", [('count by (app) (up{tier="agents"})', "{{app}}")], 0, stack=True,
      desc="One line per agent Deployment: KEDA adds copies while its queue has work (waiting + in progress) and removes them after 2 idle minutes.")
graph("Pods per node", [("count by (node) (up{job=~\"pods|postgres\"})", "{{node}}")], 12, stack=True,
      desc="Scraped pods on each VM. After a node dies its pods move to the others within ~30 s (tolerationSeconds).")
y += 8
graph("PostgreSQL replication lag (bytes behind the primary)",
      [("max by (pod) (cnpg_pg_replication_lag)", "{{pod}} (seconds)"),
       ("max by (pod) (cnpg_pg_stat_replication_replay_diff_bytes)", "{{pod}} replay diff")], 0,
      desc="CloudNativePG's exporter. Synchronous replication: a commit waits for one replica, so lag stays near zero.")
graph("Failover side: reads from a replica, chats re-queued",
      [("sum(increase(storycloud_api_read_fallbacks_total[5m])) or vector(0)", "API reads served by a replica"),
       ("max(increase(storycloud_chat_requeued_total[5m])) or vector(0)", "chat messages re-sent to the host")], 12,
      desc="Non-zero only while something is failing over: the primary database (reads fall back) or Redis (lost chat jobs re-sent).")
y += 8

dashboard = {"uid": "storycloud", "title": "StoryCloud", "tags": ["storycloud"], "timezone": "browser",
             "refresh": "5s", "time": {"from": "now-30m", "to": "now"}, "schemaVersion": 39, "panels": panels}
out = pathlib.Path(__file__).parent / "grafana" / "dashboards" / "storycloud.json"
out.write_text(json.dumps(dashboard, indent=2), encoding="utf-8", newline="\n")
print(f"wrote {out} ({len(panels)} panels)")
