"""Failover test: break one part of the running system and MEASURE what users notice.

A prober reads (GET /api/stories) and writes (POST /api/users, an idempotent upsert) every 0.5 s
through the public entrance, while one component is killed. It reports how long reads and writes
were failing, and the API's database mode (read-write / read-only) over time.

  python tools/failover_test.py <scenario> [--base http://127.0.0.1:8080] [--kubectl "wsl -e microk8s kubectl"]

  api           delete one API pod                (expect: no failed reads or writes)
  orchestrator  delete one orchestrator pod       (expect: stories keep going; leases move in <=15 s)
  postgres      delete the database PRIMARY pod   (expect: reads keep working, writes fail ~10-30 s)
  redis         delete the Redis pod (empty after) (expect: a short blip, then everything rebuilds itself)
  agent         delete every plot-agent pod       (expect: rounds wait, then continue)

Google Cloud: run it on node1 with --kubectl "sudo microk8s kubectl" and --base http://localhost (the Ingress).
"""
import argparse
import json
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("scenario", choices=["api", "orchestrator", "postgres", "redis", "agent"])
p.add_argument("--base", default="http://127.0.0.1:8080")
p.add_argument("--kubectl", default="wsl -e microk8s kubectl")
p.add_argument("--before", type=float, default=10, help="seconds to probe before breaking anything")
p.add_argument("--after", type=float, default=90, help="seconds to probe after")
args = p.parse_args()
K = shlex.split(args.kubectl) + ["-n", "storycloud"]


def kubectl(*a):
    out = subprocess.run(K + list(a), capture_output=True, text=True)
    return (out.stdout + out.stderr).strip()


def call(method, path, body=None):
    req = urllib.request.Request(args.base + path, method=method, headers={"content-type": "application/json"},
                                 data=json.dumps(body).encode() if body else None)
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


samples = []  # (t, read status, write status, database mode)
stop = threading.Event()


def probe():
    while not stop.is_set():
        t = time.time()
        rs, _ = call("GET", "/api/stories")
        ws, _ = call("POST", "/api/users", {"nickname": "failover-probe"})
        hs, h = call("GET", "/api/health")
        samples.append((t, rs, ws, (h or {}).get("database", "down" if hs != 200 else "?")))
        time.sleep(max(0, 0.5 - (time.time() - t)))


def outages(kind):
    """Longest run of failures and total failures for reads (1) or writes (2)."""
    idx = 1 if kind == "read" else 2
    longest, start, fails = 0.0, None, 0
    for t, *st in samples:
        ok = st[idx - 1] == 200
        if not ok:
            fails += 1
            start = start or t
        elif start:
            longest, start = max(longest, t - start), None
    if start:
        longest = max(longest, samples[-1][0] - start)
    return fails, longest


def break_it():
    s = args.scenario
    if s == "api":
        pod = kubectl("get", "pods", "-l", "app=api", "-o", "jsonpath={.items[0].metadata.name}")
        return f"deleted {pod}: " + kubectl("delete", "pod", pod, "--wait=false")
    if s == "orchestrator":
        pod = kubectl("get", "pods", "-l", "app=orchestrator", "-o", "jsonpath={.items[0].metadata.name}")
        return f"deleted {pod}: " + kubectl("delete", "pod", pod, "--wait=false")
    if s == "postgres":
        primary = kubectl("get", "cluster", "pg", "-o", "jsonpath={.status.currentPrimary}")
        return f"deleted PRIMARY {primary}: " + kubectl("delete", "pod", primary, "--wait=false", "--grace-period=1")
    if s == "redis":
        return kubectl("delete", "pod", "-l", "app=redis", "--wait=false")
    if s == "agent":
        return kubectl("delete", "pod", "-l", "app=plot-agent", "--wait=false")


th = threading.Thread(target=probe, daemon=True)
th.start()
time.sleep(args.before)
t_break = time.time()
before_primary = kubectl("get", "cluster", "pg", "-o", "jsonpath={.status.currentPrimary}") if args.scenario == "postgres" else ""
print(f"[{0:6.1f}s] BREAK: {break_it()}", flush=True)
last_mode = None
while time.time() - t_break < args.after:
    time.sleep(1)
    if samples:
        t, rs, ws, mode = samples[-1]
        if mode != last_mode:
            print(f"[{t - t_break:6.1f}s] read {rs} write {ws} database {mode}", flush=True)
            last_mode = mode
stop.set()
th.join()

print(f"\n=== {args.scenario}: {len(samples)} probes over {samples[-1][0] - samples[0][0]:.0f} s")
for kind in ("read", "write"):
    fails, longest = outages(kind)
    print(f"  {kind:5s}: {fails} failed probes, longest outage {longest:.1f} s")
if args.scenario == "postgres":
    print(f"  primary: {before_primary} -> {kubectl('get', 'cluster', 'pg', '-o', 'jsonpath={.status.currentPrimary}')}")
modes = sorted({m for *_, m in samples})
print(f"  database modes seen: {', '.join(modes)}")
