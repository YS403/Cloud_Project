"""End-to-end smoke test: is the WHOLE system working, as a user would see it?

Run against a started stack (CI uses mock mode, so it takes about a minute):
  python tools/smoke_test.py [--base http://127.0.0.1:8080] [--timeout 300]

Checks, in order (exit code 1 on the first failure):
  1. the API is up and the database is read-write
  2. the web page and Grafana answer
  3. a new story is written to the end by the agents (rounds, votes, commits)
  4. a reader's chat message gets an answer from an agent
  5. every passage has an audit trail: proposals with votes from other agents
Standard library only, so it runs anywhere Python 3 does.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("--base", default="http://127.0.0.1:8080")
p.add_argument("--grafana", default="http://127.0.0.1:3001", help='"" to skip the Grafana check')
p.add_argument("--timeout", type=float, default=300, help="seconds to wait for the story to finish")
args = p.parse_args()


def call(method, path, body=None, base=None):
    req = urllib.request.Request((base or args.base) + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        text = r.read().decode()
        return r.status, (json.loads(text) if text and r.headers.get_content_type() == "application/json" else text)


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what, flush=True)
    if not ok:
        sys.exit(1)


def wait_up(seconds=180):
    end = time.time() + seconds
    while time.time() < end:
        try:
            status, health = call("GET", "/api/health")
            if status == 200 and health.get("ok"):
                return health
        except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError):
            pass
        time.sleep(3)
    return {}


# 1-2: the services answer
health = wait_up()
check(health.get("ok") is True, f"API is up ({health.get('instance')})")
check(health.get("database") == "read-write", "database is read-write")
check(call("GET", "/")[0] == 200, "web page answers")
if args.grafana:
    try:
        gf = call("GET", "/api/health", base=args.grafana)[0]
    except urllib.error.URLError:
        gf = 0
    check(gf == 200, "Grafana answers")

# 3-4: a story, written to the end, while a reader chats
_, user = call("POST", "/api/users", {"nickname": "ci-smoke"})
_, story = call("POST", "/api/stories", {"title": "CI smoke test", "genre": "mystery", "max_passages": 3,
                                         "premise": "A girl named Ada and her grandad Tom find a map hidden in an old piano.",
                                         "user_id": user["id"]})
sid = story["id"]
call("POST", f"/api/stories/{sid}/chat", {"user_id": user["id"], "text": "Who is Tom?"})
print(f"     story {sid} started, waiting for the agents...", flush=True)

t0, snap = time.time(), {}
while time.time() - t0 < args.timeout:
    try:
        _, snap = call("GET", f"/api/stories/{sid}")
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        time.sleep(3)  # one network blip while waiting is not a failure; keep polling
        continue
    if snap["story"]["status"] == "finished" and any(m.get("role") for m in snap.get("chat", [])):
        break
    time.sleep(3)
s = snap.get("story", {})
check(s.get("status") == "finished" and s.get("version") == 3,
      f"story finished with 3 passages (status {s.get('status')}, v{s.get('version')}, {time.time() - t0:.0f} s)")
replies = [m for m in snap.get("chat", []) if m.get("role")]
check(bool(replies), f"reader's chat message answered by an agent ({replies[0]['role'] if replies else 'none'})")

# 5: the audit trail of every passage
for passage in snap["passages"]:
    _, proposals = call("GET", f"/api/stories/{sid}/rounds/{passage['round_id']}")
    won = [x for x in proposals if x["status"] == "won"]
    votes = won[0]["votes"] if won else None
    voters = len(votes) if isinstance(votes, (list, dict)) else 0
    check(bool(won) and voters >= 1,
          f"passage v{passage['version']}: {len(proposals)} proposals, the winner has {voters} vote(s)")

print("all checks passed")
