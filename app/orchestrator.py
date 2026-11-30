"""The orchestrator: moves every running story forward in ROUNDS.

One round for one story:
  1. read the story context and its version v from PostgreSQL
  2. DECIDE who writes: plot, character or dialogue (rules + which agent types are alive)
  3. ask that agent type for N proposals (the top reader idea goes to plot rounds)
  4. CONSENSUS: each proposal is scored by several agents of different types, with the critic's
     vote weighted most; the best weighted average wins
  5. REFINE: the editor polishes the winner (skipped if no editor answers in time)
  6. COMMIT as version v+1 only if the story is still at v; mark the idea used; push live
  7. ENDING: when a reader presses "Finish story" (status 'ending') or the last passage of a fixed
     length is due, the plot agent writes a passage that RESOLVES the story and the voters judge
     it as an ending; that commit sets 'finished' and the Host says "The End"
  8. every few passages, ask the character agent to look for new characters, in the
     background; a separate thread handles its replies

Rounds for different stories run in parallel threads, so a slow story doesn't hold up others.

SEVERAL ORCHESTRATORS (step 7): each running story is owned by exactly one orchestrator at a time,
through a LEASE in Redis (story:<id>:lease = owner, expires after LEASE_MS). The owner renews it
every few seconds; if the owner dies, the lease expires and another orchestrator takes the story.
Each one takes about a fair share (running stories / live orchestrators), so adding an orchestrator
adds capacity as well as a stand-by. If leases are ever lost (Redis wiped), two orchestrators may
briefly run the same story: the compare-and-set commit still lets only one of them write a version.
"""
import difflib
import json
import os
import re
import signal
import threading
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import common as c
from . import metrics
from . import store

N_PROPOSALS = int(os.getenv("PROPOSALS_PER_ROUND", "2"))
VOTES_PER_PROPOSAL = int(os.getenv("VOTES_PER_PROPOSAL", "2"))  # the critic + (n-1) other agent types
CRITIC_WEIGHT = float(os.getenv("CRITIC_WEIGHT", "2"))
PROPOSAL_TIMEOUT = float(os.getenv("PROPOSAL_TIMEOUT", "30"))
VOTE_TIMEOUT = float(os.getenv("VOTE_TIMEOUT", "30"))
EDIT_TIMEOUT = float(os.getenv("EDIT_TIMEOUT", "60"))
ROUND_PAUSE = float(os.getenv("ROUND_PAUSE", "2"))
MAX_PARALLEL = int(os.getenv("MAX_PARALLEL_ROUNDS", "8"))
CAST_EVERY = int(os.getenv("CAST_EVERY", "2"))    # look for new characters every N passages
MAX_CAST = int(os.getenv("MAX_CAST", "5"))        # at most N characters in a story's cast
LEASE_MS = int(os.getenv("LEASE_MS", "15000"))  # a dead orchestrator's stories move after this long

ME = f"orch-{c.NODE}-{uuid.uuid4().hex[:4]}"   # unique even with two orchestrators on one node
owned = set()                                   # stories this orchestrator holds the lease for
owned_lock = threading.Lock()

# Lua runs inside Redis atomically: "renew/release only if the lease is still MINE" (check + act
# in one step, so another orchestrator can't take it in between).
RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
# round ids must keep growing even if Redis is emptied (old rounds' proposals are looked up by id)
BUMP = ("local v = tonumber(redis.call('get', KEYS[1]) or '0') local f = tonumber(ARGV[1]) "
        "if v <= f then redis.call('set', KEYS[1], f) end return redis.call('incr', KEYS[1])")
_last_round = 0


def lease_key(story_id):
    return f"story:{story_id}:lease"


def acquire(r, story_id):
    """Take a free lease, or keep one we already hold."""
    return bool(r.set(lease_key(story_id), ME, nx=True, px=LEASE_MS)) or bool(
        r.eval(RENEW, 1, lease_key(story_id), ME, LEASE_MS))


def release(r, story_id):
    r.eval(RELEASE, 1, lease_key(story_id), ME)
    with owned_lock:
        owned.discard(story_id)


def lease_keeper(r):
    """Background thread: renew every lease we hold, and announce that this orchestrator is alive."""
    while True:
        try:
            r.set(f"orchestrator:{ME}", c.NODE, ex=10)
            with owned_lock:
                mine = list(owned)
            for sid in mine:
                if not r.eval(RENEW, 1, lease_key(sid), ME, LEASE_MS):
                    print(f"[story {sid}] lease lost - another orchestrator owns it now", flush=True)
                    with owned_lock:
                        owned.discard(sid)
        except Exception as e:
            print(f"lease_keeper: {e!r}", flush=True)
        time.sleep(LEASE_MS / 3000)


def live_orchestrators(r):
    return max(1, sum(1 for _ in r.scan_iter("orchestrator:*", count=100)))


def next_round_id(r, db):
    """A new round id. If Redis was emptied the counter restarts at 1: notice, and continue from
    the highest id already in PostgreSQL instead (so old and new rounds never share an id)."""
    global _last_round
    rid = r.incr("rounds:counter")
    if rid <= _last_round or rid == 1:
        rid = r.eval(BUMP, 1, "rounds:counter", max(store.max_round_id(db), _last_round))
    _last_round = rid
    return rid


def alive_roles(r):
    """Agent types with at least one live agent, from the heartbeat keys (10 s expiry)."""
    return {a["role"] for a in live_agents(r)}


def live_agents(r):
    agents = []
    for key in r.scan_iter("agent:*", count=500):
        raw = r.get(key)
        if raw:
            agents.append(json.loads(raw))
    return agents


def choose_writer(version, recent, recent_roles, alive):
    """Who should write next? Simple, explainable rules, then a fallback to who is alive."""
    has_speech = any('"' in t or "“" in t for t in recent[-2:])
    if version == 0:
        wanted, why = "plot", "the opening"
    elif not has_speech and recent_roles[-1:] != ["dialogue"]:
        wanted, why = "dialogue", "no one has spoken for a while"
    elif version % 4 == 3 and recent_roles[-1:] != ["character"]:
        wanted, why = "character", "time for character development"
    else:
        wanted, why = "plot", "keep the story moving"
    if wanted in alive:
        return wanted, why
    for fallback in ("plot", "character", "dialogue"):
        if fallback in alive:
            return fallback, f"{wanted} agents are down, so {fallback} writes instead"
    return None, "no writing agents are alive"


def choose_voters(author_role, alive):
    """The critic, plus other agent types (not the author's own type), weighted."""
    voters = [("critic", CRITIC_WEIGHT)] if "critic" in alive else []
    others = [ro for ro in ("plot", "character", "dialogue", "editor") if ro in alive and ro != author_role]
    voters += [(ro, 1.0) for ro in others[: max(0, VOTES_PER_PROPOSAL - len(voters))]]
    return voters


def problem_with(text, writer, recent, steer=None, final=False):
    """Rule-based guardrail, BEFORE the (slow, costly) model votes. Returns why a proposal is
    rejected, or None if it may go to the vote. Rules catch what small models often get wrong."""
    if steer:
        # a reader steered: the passage must at least involve the people they named
        named = [w for w in re.findall(r"\b[A-Z][a-z]{2,}\b", steer) if w not in ("Next", "Then", "The", "And")]
        missing = [w for w in named if not re.search(rf"\b{w}\b", text)]
        if missing:
            return f"ignores the reader's direction (no {', '.join(missing)})"
    if len(text.split()) < 8:
        return "too short"
    for old in recent:
        if difflib.SequenceMatcher(None, old.lower(), text.lower()).ratio() > 0.75:
            return "repeats an earlier passage"
    if final and text.rstrip().rstrip('"”’').endswith("?"):
        return "an ending can't end on a question"
    if writer == "dialogue" and not any(q in text for q in ('"', "“")):
        return "a dialogue passage with no spoken lines"
    return None


def collect(r, reply_to, kind, want, timeout):
    """Read replies of one kind from the round's reply stream until `want` arrive or time is up."""
    got, last, deadline = [], "0", time.time() + timeout
    while len(got) < want and time.time() < deadline:
        for _, msgs in r.xread({reply_to: last}, block=500) or []:
            for msg_id, fields in msgs:
                last = msg_id
                if fields.get("type") == kind:
                    got.append((msg_id, fields))
    return got


def send_votes(r, base, pid, p, voters, ctx, alive):
    """Ask several voters of different types to score one proposal; returns how many were asked."""
    sent = 0
    for role, weight in voters:
        r.xadd(c.jobs(role), {**base, "kind": "vote", "proposal_id": pid, "text": p["text"], "weight": weight},
               maxlen=5000, approximate=True)
        sent += 1
    return sent


def gather(r, story_id, rid, base, writer, voters, ctx, alive, steer, ready=None, want=2):
    """Read the round's reply stream ONCE for both proposals and votes. A proposal that passes the
    guardrail is sent to its voters straight away. Stops when every proposal has arrived (or
    PROPOSAL_TIMEOUT) AND every vote asked for has arrived (or VOTE_TIMEOUT after the last request).
    `ready`: proposals that already exist - they are only voted on.
    Returns (proposals seen, valid proposals, guardrail drops, votes)."""
    valid, dropped, votes = [], [], []
    seen, asked, vote_deadline = 0, 0, 0.0
    # an ending is two model calls per proposal (plan the solution, then write it): allow twice as long
    prop_deadline = time.time() + PROPOSAL_TIMEOUT * (2 if ctx.get("final") else 1)

    def arrived(pid, p):
        nonlocal seen, asked, vote_deadline
        seen += 1
        why_not = problem_with(p["text"], writer, ctx["recent"], steer=steer, final=ctx.get("final"))
        if why_not:
            c.log(r, story_id, f"round {rid}: guardrail dropped {p['author']}'s proposal ({why_not})")
            dropped.append({**p, "status": "dropped", "reason": why_not})
            metrics.GUARDRAIL.labels(writer).inc()
            return
        valid.append((pid, p))
        if voters:
            asked += send_votes(r, base, pid, p, voters, ctx, alive)
            vote_deadline = time.time() + VOTE_TIMEOUT

    for pid, p in ready or []:
        arrived(pid, p)
    last = "0"
    while True:
        now = time.time()
        waiting_props = ready is None and seen < want and now < prop_deadline
        waiting_votes = len(votes) < asked and now < vote_deadline
        if not (waiting_props or waiting_votes):
            break
        for _, msgs in r.xread({base["reply_to"]: last}, block=500) or []:
            for msg_id, fields in msgs:
                last = msg_id
                kind = fields.get("type")
                if kind == "proposal" and ready is None and seen < want and time.time() < prop_deadline:
                    arrived(msg_id, fields)
                elif kind == "vote":
                    votes.append((msg_id, fields))
    return seen, valid, dropped, votes


STEER_TRIES = int(os.getenv("STEER_TRIES", "3"))  # rounds a reader's steer is enforced before it is relaxed
CAST_WAIT = float(os.getenv("CAST_WAIT", "90"))  # max seconds to wait for the FIRST character search


def run_round(r, db, story_id):
    # After the opening, wait (briefly) for the first character search, so the people it names are
    # LOCKED in the cast before passage 2 is written - otherwise a small model renames them
    # ("Silas" in passage 1 became "Elias" in passage 2). Bounded, so a lost job can't stall a story.
    pending = r.ttl(f"story:{story_id}:cast_pending")
    if store.version(db, story_id) == 1 and pending > 0 and 300 - pending < CAST_WAIT:
        time.sleep(2)
        return None, "no_writers"  # not a real round (not counted in the metrics)
    v, ctx = store.context(db, story_id)
    alive = alive_roles(r)
    writer, why = choose_writer(v, ctx["recent"], ctx["recent_roles"], alive)
    final = ctx["final"]
    if final and v > 0 and "plot" in alive:
        writer, why = "plot", "writing the ENDING"  # resolving the story is the plot agent's job
    rid = next_round_id(r, db)
    if writer is None:
        c.log(r, story_id, f"round {rid}: waiting - {why}")
        time.sleep(5)
        return None, "no_writers"
    idea = store.top_idea(db, story_id)
    if idea and idea[2] and writer != "plot" and "plot" in alive:
        # a reader STEERED the story ("make this happen next"): events are the plot agent's job
        writer, why = "plot", "a reader is steering the story"
    elif idea and not idea[2] and (writer != "plot" or final):
        idea = None  # ordinary suggestions wait for the next plot round (and never shape the ending)
    reply_to = f"round:{rid}:replies"
    base = {"story_id": story_id, "round": rid, "base_version": v, "reply_to": reply_to, "context": json.dumps(ctx)}

    # 1. proposals - and 2. consensus, PIPELINED: each proposal goes to its voters the moment it
    # arrives, so the critic is already judging proposal 1 while proposal 2 is still being written
    # (before: wait for BOTH proposals, then vote - the round took write + write-wait + vote).
    voters = choose_voters(writer, alive)
    ready = None
    job = {**base, "kind": "write", **({"idea": idea[1], "steer": int(bool(idea[2]))} if idea else {})}
    # (the context carries final=True, so the writers resolve the story and the voters judge the ending)
    for _ in range(N_PROPOSALS):
        r.xadd(c.jobs(writer), job, maxlen=5000, approximate=True)
        c.log(r, story_id, f"round {rid}: {writer} writes ({why}), {N_PROPOSALS} proposals on v{v}"
                           + ((f", STEERED by a reader: \"{idea[1]}\"" if idea[2] else f", using reader idea \"{idea[1]}\"") if idea else ""))
        ready = None
    steer = idea[1] if idea and idea[2] else None
    # Never get STUCK on a steer: if the writers failed to follow it STEER_TRIES rounds in a row
    # (a small model, or the mock, never writes the name the reader asked for), stop enforcing it.
    misses_key = f"story:{story_id}:steer_misses:{idea[0]}" if steer else None
    if steer and int(r.get(misses_key) or 0) >= STEER_TRIES:
        c.log(r, story_id, f"round {rid}: the writers couldn't follow \"{steer}\" in {STEER_TRIES} rounds - "
                           "accepting the best passage without that check")
        steer = None
    n_props, props, dropped, votes = gather(r, story_id, rid, base, writer, voters, ctx, alive, steer,
                                            ready=ready, want=N_PROPOSALS if ready is None else len(ready))
    if not n_props:
        c.log(r, story_id, f"round {rid}: no proposals in {PROPOSAL_TIMEOUT:.0f}s - retrying")
        return writer, "no_proposals"
    if not props:
        if misses_key and steer:
            r.incr(misses_key)
            r.expire(misses_key, 3600)
        c.log(r, story_id, f"round {rid}: every proposal failed the guardrail - retrying")
        return writer, "guardrail"
    if not voters:
        c.log(r, story_id, f"round {rid}: no voting agents alive - not committing unreviewed text")
        return writer, "no_voters"
    if not votes:
        c.log(r, story_id, f"round {rid}: no votes in {VOTE_TIMEOUT:.0f}s - not committing unreviewed text")
        return writer, "no_votes"
    tally = {pid: [0.0, 0.0] for pid, _ in props}  # weighted sum, total weight
    ballots = {pid: [] for pid, _ in props}           # who voted what, for the audit trail
    for _, vote in votes:
        t = tally.setdefault(vote["proposal_id"], [0.0, 0.0])
        t[0] += float(vote["score"]) * float(vote["weight"])
        t[1] += float(vote["weight"])
        ballots.setdefault(vote["proposal_id"], []).append(
            {"voter": vote["author"], "role": vote["role"], "score": float(vote["score"]),
             "weight": float(vote["weight"]), "reason": vote.get("reason", ""), "character": vote.get("character")})

    def score(pid):
        s, w = tally.get(pid, (0, 0))
        return s / w if w else 0.0

    best_id, best = max(props, key=lambda item: score(item[0]))
    summary = ", ".join(f"{p['author']}={score(pid):.1f}" for pid, p in props)
    who_voted = "+".join(f"{ro}x{w:g}" for ro, w in voters)

    # 3. refine: the editor polishes the winner; if no editor answers, commit it as it is
    text, edited_by = best["text"], None
    if "editor" in alive:
        r.xadd(c.jobs("editor"), {**base, "kind": "edit", "text": text}, maxlen=5000, approximate=True)
        edits = collect(r, reply_to, "edit", 1, EDIT_TIMEOUT)
        if edits and edits[0][1].get("accepted") == "1":
            text, edited_by = edits[0][1]["text"], edits[0][1]["author"]
        elif edits:
            c.log(r, story_id, f"round {rid}: editor's version changed too much "
                               f"(similarity {edits[0][1].get('similarity')}) - keeping the original")
        else:
            c.log(r, story_id, f"round {rid}: editor didn't answer in {EDIT_TIMEOUT:.0f}s - committing unedited")

    # 4. commit (compare-and-set in PostgreSQL; the idea is marked used in the same transaction)
    passage = {"text": text, "author": best["author"], "role": writer, "model": best.get("model"),
               "node": best.get("node"), "score": round(score(best_id), 1), "round": rid, "edited_by": edited_by}
    done = store.commit(db, story_id, v, passage, idea_id=idea[0] if idea else None, final=final)
    nv, status = done if done else (None, None)
    # the audit trail: every proposal of this round, with its votes (what the UI swipes through)
    rows = [{**p, "score": round(score(pid), 1), "votes": ballots.get(pid, []),
             "status": "won" if (pid == best_id and nv) else "lost"} for pid, p in props] + dropped
    try:
        store.record_proposals(db, story_id, rid, v, rows, committed_version=nv)
    except Exception as e:  # history is nice to have; it must never break a round
        print(f"[story {story_id}] could not record proposals: {e!r}", flush=True)
    if nv is None:
        now = store.status(db, story_id)
        if now and now[0] not in ("running", "ending"):  # a reader paused it while the agents worked
            c.log(r, story_id, f"round {rid}: not saved - the story was {now[0]} while the agents worked")
            return writer, "stopped"
        c.log(r, story_id, f"round {rid}: REJECTED - story moved past v{v} while agents worked")
        return writer, "conflict"  # optimistic concurrency at work: another commit got there first
    # 5. tell everyone (after the commit succeeded, never before)
    r.set(c.version_key(story_id), nv)
    r.publish(c.updates(story_id), json.dumps({"type": "commit", "story_id": story_id, "version": nv, **passage}))
    if idea:
        r.publish(c.updates(story_id), json.dumps({"type": "idea_used", "idea_id": idea[0], "version": nv}))
    c.log(r, story_id, f"round {rid}: votes [{who_voted}] scores [{summary}] -> committed v{nv} by {best['author']}"
                       + (f", polished by {edited_by}" if edited_by else "") + (" - THE END" if status == "finished" else ""))
    r.expire(reply_to, 120)  # the round is over; let its reply stream disappear
    if status == "finished":
        r.delete(awaiting_key(story_id))
        r.publish(c.updates(story_id), json.dumps({"type": "status", "story_id": story_id, "status": "finished"}))
        say(r, db, story_id, "Host", "host", f"The End. The story finished after {nv} passages - thanks for reading!",
            intent="prompt")
        return writer, "committed"
    if "character" in alive and (nv <= 2 or nv % CAST_EVERY == 0):
        request_cast(r, db, story_id, nv)
    return writer, "committed"


def request_cast(r, db, story_id, version):
    """Ask the character agent to find new characters for the cast (their character sheets). Background."""
    if not r.set(f"story:{story_id}:cast_pending", version, nx=True, ex=300):
        return
    _, ctx = store.context(db, story_id)
    known = [ch["name"] for ch in ctx["cast"]]
    r.xadd(c.jobs("character"), {"kind": "cast", "story_id": story_id, "round": "cast", "base_version": version,
                                 "known": json.dumps(known), "context": json.dumps(ctx, default=str),
                                 "reply_to": c.CAST_REPLIES}, maxlen=1000, approximate=True)


def say(r, db, sid, author, role, text, intent=None):
    """An agent's message in the story's chat (stored, and pushed live)."""
    msg = store.add_chat(db, sid, author, text, role=role, intent=intent)
    r.publish(c.updates(sid), json.dumps({"type": "chat", "message": msg}, default=str))


def publish_cast(r, db, sid):
    r.publish(c.updates(sid), json.dumps({"type": "cast", "cast": store.cast(db, sid)}, default=str))


def handle_cast(r, db, m):
    """The character agent found new characters: each gets a character sheet in the cast."""
    sid = int(m["story_id"])
    r.delete(f"story:{sid}:cast_pending")
    found = json.loads(m["characters"])
    room = max(0, MAX_CAST - len(store.cast(db, sid)))  # a cap keeps model calls (CPU) bounded
    added = store.add_characters(db, sid, found[:room], created_by=m["author"]) if room else []
    if added:
        publish_cast(r, db, sid)
        c.log(r, sid, f"cast: {m['author']} added {', '.join(added)} to the cast")
        say(r, db, sid, m["author"], "character",
            f"I've added {', '.join(added)} to the cast. Their character sheets keep them consistent from now on.")


def handle_chat(r, db, m):
    """The host agent's reading of a reader's message - now ACT on it."""
    sid, reading = int(m["story_id"]), json.loads(m["reading"])
    intent, name, traits = reading["intent"], reading["character"], reading["traits"]
    if intent in ("suggestion", "other") and r.exists(awaiting_key(sid)):
        # the Host just asked "what happens next?": a plain answer ("the lights go out") is a steer
        # (the reader's OWN words, never the model's paraphrase: it wrote "Respond to the reader's message")
        intent, reading["direction"] = "steer", re.sub(r"^(next|then|now|after that)[,:]?\s*", "", m["text"], flags=re.I).strip()
    if m.get("message_id") and not store.claim_chat(db, int(m["message_id"]), intent or "other"):
        return  # already answered (a duplicate after a re-queue): act on each message only ONCE
    if intent == "character_trait" and name and traits:
        # match the reader's name to the cast ("sam" -> "Sam Carter"), else create the character
        match = next((ch["name"] for ch in store.cast(db, sid)
                      if ch["name"].lower() == name.lower() or ch["name"].split()[0].lower() == name.lower()), name)
        final, created = store.lock_traits(db, sid, match, traits)
        # "Sam has a mum named Nani": Nani is a new character too - add her to the cast
        newcomers = []
        for other in re.findall(r"\b(?:named|called)\s+([A-Za-z][\w'-]{1,30})", m["text"]):
            other = other.capitalize()
            if other.lower() != final.lower():
                newcomers += store.add_characters(db, sid, [{"name": other, "description": f"from the chat: {m['text'][:120]}",
                                                             "personality": "", "voice": "", "goal": ""}],
                                                  created_by="a reader (chat)")
        publish_cast(r, db, sid)
        facts = ", ".join(f"{t['key'].replace('_', ' ')} = {t['value']}" for t in traits)
        reply = (f"Got it - {final}: {facts}. Locked 🔒, so every agent must keep it."
                 + (f" ({final} is new, so I've added them to the cast.)" if created else "")
                 + (f" I've also added {', '.join(newcomers)} to the cast." if newcomers else ""))
        c.log(r, sid, f"chat: a reader locked {final}: {facts}")
    elif intent in ("steer", "suggestion") and (reading["direction"] or m["text"]):
        idea = store.add_idea(db, sid, reading["direction"] or m["text"], steer=intent == "steer")
        r.publish(c.updates(sid), json.dumps({"type": "idea", "idea": idea}, default=str))
        reply = (f"Steering: the Plot agent will make this happen in the next passage - \"{idea['text']}\""
                 if intent == "steer" else f"Noted for a later plot round: \"{idea['text']}\"")
        c.log(r, sid, f"chat: reader {'steered' if intent == 'steer' else 'suggested'}: {idea['text']}")
    else:
        reply = reading["reply"] or "Thanks! Tell me what should happen next, or a fact about a character."
    say(r, db, sid, m["author"], "host", reply, intent=intent)


REPLY_HANDLERS = {c.CAST_REPLIES: handle_cast, c.CHAT_REPLIES: handle_chat}


def requeue_chats(r, db):
    """Background thread: Redis is disposable, so a reader's chat job can be lost with it (a wipe,
    a restart without a disk). PostgreSQL still has the message, unanswered: send it to the host
    again. One orchestrator does it at a time (a short lock); claim_chat stops double answers."""
    while True:
        time.sleep(30)
        try:
            if not r.set("lock:requeue_chats", ME, nx=True, ex=25):
                continue
            for mid, sid, uid, text, version in store.unanswered_chats(db):
                if not r.set(f"chat:{mid}:requeued", 1, nx=True, ex=300):
                    continue  # re-sent less than 5 minutes ago: give the host time
                v, ctx = store.context(db, sid)
                cast_names = [ch["name"] for ch in ctx["cast"]]
                r.xadd(c.jobs("host"), {"kind": "chat", "story_id": sid, "round": "chat", "base_version": v,
                                        "message_id": mid, "text": text, "user_id": uid or "",
                                        "cast": json.dumps(cast_names), "reply_to": c.CHAT_REPLIES,
                                        "context": json.dumps({"premise": ctx["premise"], "recent": ctx["recent"][-3:],
                                                               "cast": ctx["cast"]}, default=str)},
                       maxlen=2000, approximate=True)
                c.log(r, sid, f"chat: message {mid} had no answer (its job was lost) - sent to the host again")
                metrics.CHAT_REQUEUED.inc()
        except Exception as e:
            print(f"requeue_chats: {e!r}", flush=True)


def replies_loop(r, db):
    """Background thread: act on results that arrive outside story rounds - new cast members
    and the host's readings of chat messages. A consumer group means that
    with several orchestrators (step 7) each result is handled once."""
    def groups():
        for stream in REPLY_HANDLERS:
            try:
                r.xgroup_create(stream, "orchestrator", id="0", mkstream=True)
            except Exception:
                pass  # already exists
    groups()
    me = ME
    while True:
        try:
            streams = {s: ">" for s in REPLY_HANDLERS}
            for stream, msgs in r.xreadgroup("orchestrator", me, streams, count=5, block=3000) or []:
                for msg_id, m in msgs:
                    try:
                        REPLY_HANDLERS[stream](r, db, m)
                    except Exception as e:
                        print(f"{stream}: could not handle {msg_id}: {e!r}", flush=True)
                    finally:
                        r.xack(stream, "orchestrator", msg_id)
        except Exception as e:
            if "NOGROUP" in str(e):
                groups()  # Redis was emptied: recreate the reply groups
                continue
            print(f"replies_loop: {e!r}", flush=True)
            time.sleep(2)


def awaiting_key(story_id):
    return f"story:{story_id}:awaiting"  # set = the story waits for a reader to say what happens next


def watching(r, story_id):
    """How many readers have the story open right now (the API refreshes this every few seconds)."""
    return r.zcount(f"story:{story_id}:viewers", time.time() - 20, "+inf")


def ask_readers(r, db, story_id):
    """After each passage the story WAITS for its readers: the HOST asks what should happen next,
    and the next round starts only when a reader steers (or presses "Let the agents decide").
    The wait costs nothing - the scheduler just skips the story (see waiting()). Nobody reading
    an open-ended story = pause it instead (no endless writing to an empty room)."""
    row = store.status(db, story_id)
    if not row or row[0] != "running" or (row[2] is not None and row[1] >= row[2]):
        return
    v, unlimited = row[1], row[2] is None
    if not watching(r, story_id):
        if unlimited and store.set_status(db, story_id, "paused"):
            r.publish(c.updates(story_id), json.dumps({"type": "status", "story_id": story_id, "status": "paused"}))
            c.log(r, story_id, f"paused after passage {v}: nobody is reading")
        return
    idea = store.top_idea(db, story_id)
    if idea and idea[2]:
        return  # a reader already steered while this passage was being written: go straight on
    r.set(awaiting_key(story_id), v)
    say(r, db, story_id, "Host", "host",
        f"Passage {v} is done. What should happen next? Tell me (for example \"the lights go out\"), "
        "or press \"Let the agents decide\".", intent="prompt")
    r.publish(c.updates(story_id), json.dumps({"type": "awaiting", "version": v}))
    c.log(r, story_id, f"waiting for the readers after passage {v}")


def waiting(r, db, story_id):
    """Is this story waiting for its readers? Releases it as soon as a reader has steered."""
    if not r.exists(awaiting_key(story_id)):
        return False
    now = store.status(db, story_id)
    if now and now[0] == "ending":
        stop_waiting(r, story_id, "a reader finished the story - writing the ending")
        return False
    idea = store.top_idea(db, story_id)
    if idea and idea[2]:
        stop_waiting(r, story_id, "a reader steered")
        return False
    return True


def stop_waiting(r, story_id, why):
    if r.delete(awaiting_key(story_id)):
        r.publish(c.updates(story_id), json.dumps({"type": "awaiting", "version": 0}))
        c.log(r, story_id, f"carrying on: {why}")


def story_loop(r, db, story_id, active):
    started = time.time()
    try:
        writer, result = run_round(r, db, story_id)
        if result != "no_writers":  # waiting rounds aren't real rounds
            metrics.ROUNDS.labels(writer or "none", result).inc()
            metrics.ROUND_SECONDS.labels(result).observe(time.time() - started)
        if result == "committed":
            ask_readers(r, db, story_id)
        time.sleep(ROUND_PAUSE)
    except Exception as e:
        print(f"[story {story_id}] round failed: {e!r}", flush=True)
        metrics.ROUNDS.labels("none", "error").inc()
        time.sleep(2)
    finally:
        active.discard(story_id)


def main():
    r = c.connect_redis()
    c.ensure_groups(r)
    db = store.pool()
    metrics.watch_system(r, db)  # queue backlogs, live agents, stories: read at each scrape
    # start every series at 0 (see agent.py: otherwise the first round of each kind is invisible)
    results = ("committed", "conflict", "stopped", "no_proposals", "guardrail", "no_voters", "no_votes")
    for result in results:
        metrics.ROUND_SECONDS.labels(result)
    for writer in ("plot", "character", "dialogue"):
        metrics.GUARDRAIL.labels(writer)
        for result in results:
            metrics.ROUNDS.labels(writer, result)
    metrics.ROUNDS.labels("none", "error")
    metrics.serve()
    print("orchestrator started", flush=True)
    # Graceful shutdown on SIGTERM (Kubernetes' "please stop"): exit straight away. A round that
    # was mid-way is safe to abandon - its jobs time out, nothing was committed, and the version
    # check stops a duplicate commit when the next orchestrator runs the story.
    def shutdown(*_):
        # hand our stories over at once (don't make the others wait for the leases to expire)
        with owned_lock:
            mine = list(owned)
        for sid in mine:
            try:
                release(r, sid)
            except Exception:
                pass
        r.delete(f"orchestrator:{ME}")
        print(f"{ME}: shutdown requested, released {len(mine)} stories, exiting", flush=True)
        os._exit(0)
    signal.signal(signal.SIGTERM, shutdown)
    r.set(f"orchestrator:{ME}", c.NODE, ex=10)
    threading.Thread(target=lease_keeper, args=(r,), daemon=True).start()
    threading.Thread(target=replies_loop, args=(r, db), daemon=True).start()
    threading.Thread(target=requeue_chats, args=(r, db), daemon=True).start()
    print(f"{ME} ready (lease {LEASE_MS} ms)", flush=True)
    active = set()  # stories with a round in progress
    with ThreadPoolExecutor(MAX_PARALLEL) as workers:
        while True:
            try:
                running = [sid for (sid,) in store.running_stories(db)]
                fair = min(MAX_PARALLEL, max(1, math.ceil(len(running) / live_orchestrators(r))))
                with owned_lock:
                    mine = set(owned)
                for sid in mine - set(running):          # finished or paused: let the lease go
                    release(r, sid)
                    mine.discard(sid)
                for sid in list(mine):
                    if len(mine) <= fair:
                        break
                    if sid not in active:                # above our share (another one joined): give some back
                        release(r, sid)
                        mine.discard(sid)
                        print(f"[story {sid}] handed over to balance the load", flush=True)
                for sid in running:
                    if sid not in mine and len(mine) < fair and acquire(r, sid):
                        mine.add(sid)
                        with owned_lock:
                            owned.add(sid)
                        print(f"[story {sid}] lease taken by {ME}", flush=True)
                for sid in mine:
                    if sid not in active and not waiting(r, db, sid):
                        active.add(sid)
                        workers.submit(story_loop, r, db, sid, active)
            except Exception as e:
                print(f"scheduler: {e!r}", flush=True)
            c.alive()  # for the Kubernetes liveness probe
            time.sleep(1)


if __name__ == "__main__":
    main()
