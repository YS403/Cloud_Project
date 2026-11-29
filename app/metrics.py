"""Prometheus metrics: the numbers each service exposes for monitoring.

Prometheus PULLS: every few seconds it asks each container for GET /metrics and stores the
answer as time series. Grafana then draws graphs from Prometheus (see monitoring/).

  agents        :9100/metrics  jobs done, how long they took, tokens per second
  orchestrator  :9100/metrics  rounds (committed / conflict / ...), round time, and a snapshot
                               of the whole system: queue backlogs, live agents, stories by status
  api           :8000/metrics  requests, latency, open WebSockets (live readers)

Only Prometheus inside the cluster reads these ports; the gateway / Ingress never routes to them.
"""
import json
import os

from prometheus_client import Counter, Gauge, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import REGISTRY

PORT = int(os.getenv("METRICS_PORT", "9100"))

# Model calls on a CPU take seconds to minutes, so the buckets go up to 5 minutes.
SLOW = (1, 2, 5, 10, 20, 30, 60, 90, 120, 180, 300)

# ---- agents ----
JOBS = Counter("storycloud_agent_jobs_total", "Jobs an agent finished", ["role", "kind", "outcome"])
JOB_SECONDS = Histogram("storycloud_agent_job_seconds", "Time to do one job (mostly the model call)",
                        ["role", "kind"], buckets=SLOW)
TOKENS = Counter("storycloud_agent_tokens_total", "Tokens the model generated for this agent", ["role"])
GEN_SECONDS = Counter("storycloud_agent_generation_seconds_total", "Time the model spent generating those tokens", ["role"])
TOK_PER_S = Gauge("storycloud_agent_tokens_per_second", "Generation speed of the LAST call (stays put when idle; graph tokens/generation seconds instead)", ["role"])
BUSY = Gauge("storycloud_agent_busy", "1 while the agent is working on a job", ["role"])

# ---- orchestrator ----
ROUNDS = Counter("storycloud_rounds_total", "Story rounds by how they ended", ["writer", "result"])
ROUND_SECONDS = Histogram("storycloud_round_seconds", "Time for one round, proposals to commit",
                          ["result"], buckets=SLOW + (450, 600))
GUARDRAIL = Counter("storycloud_guardrail_drops_total", "Proposals the rule-based guardrail rejected", ["writer"])
CHAT_REQUEUED = Counter("storycloud_chat_requeued_total", "Readers' chat messages sent to the host again (their job was lost)")

# ---- api ----
REQUESTS = Counter("storycloud_http_requests_total", "API requests", ["method", "route", "status"])
LATENCY = Histogram("storycloud_http_request_seconds", "API response time", ["route"],
                    buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5))
SOCKETS = Gauge("storycloud_websockets_open", "Open WebSocket connections on this API copy")
READ_ONLY = Counter("storycloud_api_read_fallbacks_total", "Reads served by a database REPLICA because the primary was unreachable")
REDIS_DOWN = Counter("storycloud_api_redis_skipped_total", "Live updates or jobs the API skipped because Redis was unreachable (the change itself was saved)")


def serve():
    """Workers (agents, orchestrator) have no web server of their own: start a tiny one."""
    start_http_server(PORT)


class SystemCollector:
    """Read at scrape time (not stored): the state of the whole system, as the orchestrator sees it.
    Only ONE service should register this, or every number would be counted twice."""

    def __init__(self, r, db):
        self.r, self.db = r, db

    def collect(self):
        lag = GaugeMetricFamily("storycloud_queue_waiting", "Jobs in a queue no agent has picked up yet", labels=["queue"])
        pending = GaugeMetricFamily("storycloud_queue_in_progress", "Jobs taken by an agent but not finished", labels=["queue"])
        alive = GaugeMetricFamily("storycloud_agents_alive", "Live agents (fresh heartbeat) by role", labels=["role"])
        stories = GaugeMetricFamily("storycloud_stories", "Stories by status", labels=["status"])
        try:
            for key in self.r.scan_iter("jobs:*", count=500):
                if self.r.type(key) != "stream":
                    continue
                for g in self.r.xinfo_groups(key):
                    # lag = entries never delivered to the group (Redis 7+); fall back to 0 if unknown
                    lag.add_metric([key], float(g.get("lag") or 0))
                    pending.add_metric([key], float(g.get("pending") or 0))
            counts = {}
            for key in self.r.scan_iter("agent:*", count=500):
                raw = self.r.get(key)
                if raw:
                    role = json.loads(raw).get("role", "?")
                    counts[role] = counts.get(role, 0) + 1
            for role, n in counts.items():
                alive.add_metric([role], n)
            with self.db.connection() as conn:
                for status, n in conn.execute("SELECT status, count(*) FROM stories GROUP BY status").fetchall():
                    stories.add_metric([status], n)
        except Exception as e:  # a scrape must never crash the orchestrator
            print(f"metrics: {e!r}", flush=True)
        yield from (lag, pending, alive, stories)


def watch_system(r, db):
    REGISTRY.register(SystemCollector(r, db))
