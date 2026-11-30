"""Trace one story through every agent: who wrote each passage, who voted and why, what the editor
did, what the host and the character agent did, and each agent's job counters.

  python tools/trace_story.py [--base http://127.0.0.1:8080] [--passages 5] [--finish]

It starts a story, talks to the Host while it runs (a fact, a question and a steer), waits for the
end, then prints the trace and a pass/fail line per agent, plus a check that the story ENDED (it
finished at the right passage and the Host said "The End"). Standard library only.
  default   fixed length: the last passage is written as the ending
  --finish  no length (like the web UI): keeps resuming it, then presses "Finish story" after
            --passages - 1 passages, so the agents write one more passage as the ending
"""
import argparse
import json
import sys
import time
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("--base", default="http://127.0.0.1:8080")
p.add_argument("--prometheus", default="http://127.0.0.1:9090", help='"" to skip the job counters')
p.add_argument("--passages", type=int, default=5)
p.add_argument("--timeout", type=float, default=1500)
p.add_argument("--finish", action="store_true", help='no fixed length: press "Finish story" instead')
args = p.parse_args()


def call(method, path, body=None, base=None):
    req = urllib.request.Request((base or args.base) + path, method=method, headers={"content-type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"null")
        except OSError:
            if attempt == 4:
                raise
            time.sleep(3)


def jobs_by_role():
    if not args.prometheus:
        return {}
    q = urllib.request.quote("sum by (role, kind, outcome) (storycloud_agent_jobs_total)")
    res = call("GET", f"/api/v1/query?query={q}", base=args.prometheus)["data"]["result"]
    return {(x["metric"]["role"], x["metric"]["kind"], x["metric"]["outcome"]): float(x["value"][1]) for x in res}


before = jobs_by_role()
story = call("POST", "/api/stories", {"title": "Agent trace", "genre": "mystery",
                                      "max_passages": None if args.finish else args.passages,
                                      "premise": "A night guard named Omar hears a piano playing in the closed museum. "
                                                 "His sister Lina, a detective, arrives to help."})
sid = story["id"]
print(f"story {sid}: {args.passages} passages" + (" (Finish story pressed before the last)" if args.finish else ""),
      flush=True)
call("POST", f"/api/stories/{sid}/chat", {"text": "Omar is 40 years old"})
call("POST", f"/api/stories/{sid}/chat", {"text": "Who is Lina?"})
steered = finish_pressed = False
t0 = time.time()
while time.time() - t0 < args.timeout:
    snap = call("GET", f"/api/stories/{sid}")
    v = snap["story"]["version"]
    if v >= 1 and not steered:
        call("POST", f"/api/stories/{sid}/chat", {"text": "Next, the alarm goes off and Omar runs to the main hall"})
        steered = True
        print(f"  [{time.time() - t0:4.0f}s] v{v}: reader steered", flush=True)
    status = snap["story"]["status"]
    if status == "finished":
        break
    if args.finish and not finish_pressed and v >= args.passages - 1:
        call("POST", f"/api/stories/{sid}/status", {"status": "ending"})  # the web UI's "Finish story"
        finish_pressed = True
        print(f"  [{time.time() - t0:4.0f}s] v{v}: pressed Finish story", flush=True)
    elif args.finish and not finish_pressed:
        # nobody has the page open, so an open-ended story pauses or waits after each passage: carry on
        if status == "paused":
            call("POST", f"/api/stories/{sid}/status", {"status": "running"})
        elif snap.get("awaiting"):
            call("POST", f"/api/stories/{sid}/continue")
    time.sleep(5)
snap = call("GET", f"/api/stories/{sid}")
print(f"  [{time.time() - t0:4.0f}s] finished: v{snap['story']['version']}\n", flush=True)

seen = {"plot": set(), "character": set(), "dialogue": set(), "editor": set(), "critic": set(), "host": set()}
print("=" * 100)
for pas in snap["passages"]:
    props = call("GET", f"/api/stories/{sid}/rounds/{pas['round_id']}")
    print(f"PASSAGE {pas['version']}  written by {pas['role'].upper()}  (round {pas['round_id']}, score {pas['score']})"
          + ("  polished by the EDITOR" if pas.get("edited_by") else "  (editor: no change / skipped)"))
    seen[pas["role"]].add("wrote")
    if pas.get("edited_by"):
        seen["editor"].add("edited")
    for x in props:
        votes = x["votes"] if isinstance(x["votes"], list) else json.loads(x["votes"] or "[]")
        tag = {"won": "WON ", "lost": "lost", "dropped": "DROP"}.get(x["status"], x["status"])
        print(f"  {tag} {x['agent_id'] or ''} score {x['score']}" + (f" - guardrail: {x['reason']}" if x["status"] == "dropped" else ""))
        for vote in votes:
            role = vote.get("role") or (vote.get("voter") or "?").split("-")[0]
            seen.setdefault(role, set()).add("voted")
            print(f"       {role:9s} x{vote.get('weight', '?')}  {vote.get('score')}  \"{str(vote.get('reason', ''))[:80]}\"")
    print(f"  text: {pas['text'][:160]}...\n")

if snap["passages"]:
    print(f"THE ENDING (passage {snap['passages'][-1]['version']}, in full - read it: does it resolve the story?)\n"
          f"  {snap['passages'][-1]['text']}\n")
print("CHAT (the Host's work)")
for m in snap["chat"]:
    who = m["role"] or "reader"
    if m["role"]:
        seen.setdefault(m["role"], set()).add("chat")
    print(f"  {who:9s} [{m['intent'] or ''}] {m['text'][:110]}")
print("\nCAST (the character agent's sheets + locked facts)")
for ch in snap["cast"]:
    traits = ", ".join(f"{k}={t['value']}" for k, t in (ch.get("traits") or {}).items())
    print(f"  {ch['name']:8s} by {ch['created_by']:24s} {traits}")
    if ch["created_by"].startswith("character"):
        seen["character"].add("cast")

after = jobs_by_role()
if after:
    print("\nJOBS DONE DURING THIS TRACE (Prometheus storycloud_agent_jobs_total)")
    for role in ("plot", "character", "dialogue", "editor", "critic", "host"):
        parts = []
        for (ro, kind, outcome), n in sorted(after.items()):
            d = n - before.get((ro, kind, outcome), 0)
            if ro == role and d > 0:
                parts.append(f"{kind} {outcome} x{d:.0f}")
        print(f"  {role:9s} " + (", ".join(parts) or "-"))

ended = (snap["story"]["status"] == "finished" and snap["story"]["version"] == args.passages
         and any("The End" in m["text"] for m in snap["chat"] if m["role"] == "host"))
print("\nVERDICT")
expect = {"plot": "wrote", "dialogue": "wrote", "character": "cast", "editor": "edited", "critic": "voted", "host": "chat"}
ok = True
for role, need in expect.items():
    good = need in seen[role]
    ok &= good
    print(f"  {'PASS' if good else 'FAIL'} {role:9s} {', '.join(sorted(seen[role])) or 'did nothing'}")
print(f"  {'PASS' if ended else 'FAIL'} ending    "
      + (f"finished at v{args.passages}, last passage written as the ending, Host said The End" if ended
         else f"status {snap['story']['status']} at v{snap['story']['version']}"))
ok &= ended
sys.exit(0 if ok else 1)
