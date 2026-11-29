"""Throughput test of the WRITING path: how many passages per minute does the whole system commit?

k6 (tools/load/readers.js) measures READERS. This measures the agents' work: it starts N stories
at the same moment, waits until they are finished (or the time is up), then reads the commit times
of every passage from PostgreSQL (through the API) and reports:

  passages committed, passages per minute (throughput), time per passage p50 / p95 / max (runtime),
  failed HTTP calls, and which VMs and agents wrote the winning passages (distribution).

It only does something when YOU run it; it changes nothing except creating the test stories.

  python3 tools/throughput_test.py --base http://<public ip> --stories 3 --label "3 stories, 1 copy each"

Run it twice for a fair comparison: same --stories, before and after adding agent copies (or a
node). With the real model the model is the bottleneck; with LLM_PROVIDER=mock you measure the
system itself (queues, database, scaling). See docs/steps/12-gcp-runbook.md.
Each run appends one line to --csv (default docs/evidence/throughput.csv). Standard library only.
"""
import argparse
import csv
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("--base", default="http://127.0.0.1:8080")
p.add_argument("--stories", type=int, default=3, help="stories started at the same moment")
p.add_argument("--passages", type=int, default=5, choices=range(2, 6), help="passages per story (2-5)")
p.add_argument("--timeout", type=float, default=1800, help="seconds to wait for the stories")
p.add_argument("--label", default="", help="what is being measured, e.g. '3 stories, 2 plot agents'")
p.add_argument("--csv", default="docs/evidence/throughput.csv")
p.add_argument("--keep-running", action="store_true",
               help="leave unfinished stories running at the end (default: pause them)")
args = p.parse_args()
errors = 0


def call(method, path, body=None):
    global errors
    req = urllib.request.Request(args.base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode() or "null")
    except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError) as e:
        errors += 1
        print(f"  ! {method} {path}: {e}", flush=True)
        return None


def ts(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


health = call("GET", "/api/health") or {}
print(f"API: {health.get('instance')}  database: {health.get('database')}", flush=True)
if health.get("database") != "read-write":
    sys.exit("the database is not read-write: fix that first")

run = time.strftime("%H%M%S")
ids = []
t0 = time.time()
for i in range(args.stories):
    s = call("POST", "/api/stories", {"title": f"Throughput test {run}-{i + 1}", "genre": "mystery",
                                      "premise": "A lighthouse keeper finds a letter addressed to someone who "
                                                 "drowned fifty years ago, and the ink is still wet.",
                                      "max_passages": args.passages})
    if s:
        ids.append(s["id"])
print(f"started {len(ids)} stories: {ids}", flush=True)
if not ids:
    sys.exit("no story could be created")

target = len(ids) * args.passages
deadline = t0 + args.timeout
done = 0
while time.time() < deadline:
    rows = call("GET", "/api/stories") or []
    mine = [r for r in rows if r["id"] in ids]
    done = sum(r["version"] for r in mine)
    finished = sum(1 for r in mine if r["status"] == "finished")
    print(f"  {time.time() - t0:6.0f}s  passages {done}/{target}  finished stories {finished}/{len(ids)}", flush=True)
    if finished == len(ids):
        break
    time.sleep(10)
wall = time.time() - t0

# the commit time of every passage, from PostgreSQL (server clock: exact, not limited by polling)
gaps, nodes, agents, first_created, last_commit = [], {}, {}, None, None
for sid in ids:
    snap = call("GET", f"/api/stories/{sid}") or {}
    prev = ts(snap["story"]["created_at"]) if snap.get("story") else None
    if prev is not None:
        first_created = prev if first_created is None else min(first_created, prev)
    for psg in snap.get("passages", []):
        t = ts(psg["created_at"])
        if prev is not None:
            gaps.append(t - prev)
        prev = t
        last_commit = t if last_commit is None else max(last_commit, t)
        nodes[psg.get("node") or "?"] = nodes.get(psg.get("node") or "?", 0) + 1
        role = psg.get("role") or "?"
        agents[role] = agents.get(role, 0) + 1
    if not args.keep_running and snap.get("story", {}).get("status") == "running":
        call("POST", f"/api/stories/{sid}/status", {"status": "paused"})

committed = len(gaps)
# from the first story's creation to the last commit, both on the server's clock
busy = max(1e-9, (last_commit - first_created) if committed and first_created else wall)
result = {
    "time": time.strftime("%Y-%m-%d %H:%M"), "label": args.label, "stories": len(ids),
    "passages_target": target, "passages_committed": committed,
    "stories_finished": sum(1 for r in (call("GET", "/api/stories") or []) if r["id"] in ids and r["status"] == "finished"),
    "seconds": round(busy, 1), "passages_per_min": round(committed / busy * 60, 2),
    "passage_s_p50": round(statistics.median(gaps), 1) if gaps else None,
    "passage_s_p95": round(pct(gaps, 0.95), 1) if gaps else None,
    "passage_s_max": round(max(gaps), 1) if gaps else None,
    "http_errors": errors,
    "nodes": " ".join(f"{k}:{v}" for k, v in sorted(nodes.items())),
    "writer_roles": " ".join(f"{k}:{v}" for k, v in sorted(agents.items())),
}
print()
for k, v in result.items():
    print(f"{k:>20}  {v}")

os.makedirs(os.path.dirname(args.csv) or ".", exist_ok=True)
new = not os.path.exists(args.csv)
with open(args.csv, "a", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(result))
    if new:
        w.writeheader()
    w.writerow(result)
print(f"\nappended to {args.csv}")
