"""The API service: REST for actions, WebSockets for live updates.

  REST       GET  /api/health                 is this instance ready? (Kubernetes probes later)
             POST /api/users                  {nickname} -> get or create a user (no passwords)
             GET  /api/stories                list of stories
             POST /api/stories                create a story
             GET  /api/stories/{id}           full state of one story
             POST /api/stories/{id}/status    pause / resume / finish (ending)
             POST /api/stories/{id}/ideas     suggest an idea
             POST /api/ideas/{id}/vote        upvote an idea (once per user)
  WebSocket  /ws/home                         live updates for the story list
             /ws/stories/{id}                 snapshot on connect, then live updates

STATELESS: no story data is kept in memory. A new viewer gets a snapshot from PostgreSQL; live
updates arrive from Redis Pub/Sub. So any number of API copies can run behind the gateway, and
users connected to different copies still see the same story.
"""
import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import psycopg
import redis.asyncio as aioredis
from redis.exceptions import RedisError
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import BaseModel, Field

from prometheus_client import make_asgi_app

from . import common as c
from . import metrics

INSTANCE = os.getenv("POD_NAME") or f"api-{c.NODE}"  # Kubernetes passes the pod's name
r = aioredis.from_url(c.REDIS_URL, decode_responses=True)
# check=: test each connection before use, so after a database failover the pool reconnects to the
# NEW primary instead of handing out dead connections. timeout=3: fail fast, don't hang a request.
db = AsyncConnectionPool(c.DATABASE_URL, min_size=1, max_size=10, open=False, timeout=3,
                         kwargs={"row_factory": dict_row}, check=AsyncConnectionPool.check_connection)
# replicas (optional): reads fall back here while the primary is unreachable (CAP: during a failover
# readers get possibly-a-second-stale data - Availability - while writes wait - Consistency)
ro = AsyncConnectionPool(c.DATABASE_RO_URL, min_size=0, max_size=5, open=False, timeout=3,
                         kwargs={"row_factory": dict_row}, check=AsyncConnectionPool.check_connection) \
    if c.DATABASE_RO_URL else None
DB_DOWN = (psycopg.OperationalError, PoolTimeout)

QUEUE_MAX = 500  # messages a viewer may fall behind before we drop them (slow-consumer guard)


class Conn:
    """One browser connection: an id (for presence) and its own outgoing queue.

    Only ONE task (writer) ever sends on a socket. Without this, the relay could send a draft
    while the snapshot was still being written, the two frames got interleaved on the wire,
    and browsers dropped the corrupted connection.
    """

    def __init__(self):
        self.cid = uuid.uuid4().hex
        self.queue: asyncio.Queue[str] = asyncio.Queue(QUEUE_MAX)
        self.dropped = False

    def push(self, text):
        try:
            self.queue.put_nowait(text)
        except asyncio.QueueFull:
            self.dropped = True  # too slow: the writer closes it, the browser reconnects + resyncs

    async def writer(self, ws):
        while not self.dropped:
            await ws.send_text(await self.queue.get())
        await ws.close(code=1013)  # "try again later"


# connections on THIS instance, grouped by room ("home" or a story id)
rooms: dict[str, dict[WebSocket, Conn]] = {}
HOME_TYPES = {"commit", "created", "status"}  # which story messages the home page cares about
last_viewers: dict[str, int] = {}  # viewer count this instance last announced, per story


def dumps(obj):
    return json.dumps(obj, default=str)  # default=str turns dates into text


async def notify(channel, message):
    """Push a live update AFTER the change is saved in PostgreSQL. Best effort: if Redis is
    restarting, the change is still saved and viewers see it on their next snapshot, so the request
    must not fail (a failed "create story" would make the user retry and create it twice)."""
    try:
        await r.publish(channel, message)
    except RedisError:
        metrics.REDIS_DOWN.inc()


# ---- live updates: one Redis subscription per instance, fanned out to local sockets --------

async def send_room(room, text):
    for conn in list(rooms.get(room, {}).values()):
        conn.push(text)  # never blocks: a slow browser can't hold up everyone else


async def relay():
    """Forward every story's updates from Redis to the sockets in that story's room.

    ONE pattern subscription per API instance (not one per viewer): 5,000 viewers on this
    instance still use a single Redis connection.
    """
    while True:
        try:
            pubsub = r.pubsub()
            await pubsub.psubscribe("story:*:updates")
            async for msg in pubsub.listen():
                if msg["type"] != "pmessage":
                    continue
                story_id = msg["channel"].split(":")[1]
                await send_room(story_id, msg["data"])
                if json.loads(msg["data"]).get("type") in HOME_TYPES:
                    await send_room("home", msg["data"])
        except Exception as e:
            print(f"relay: {e!r}, reconnecting", flush=True)
            await asyncio.sleep(1)


async def presence(story_id, force=False):
    """Count viewers of a story across ALL API instances. Each connection is an entry in a Redis
    sorted set scored by last-seen time; entries not refreshed for 20 s (a crashed instance)
    drop out by themselves."""
    key = f"story:{story_id}:viewers"
    await r.zremrangebyscore(key, 0, time.time() - 20)
    n = await r.zcard(key)
    if not force and last_viewers.get(str(story_id)) == n:
        return  # unchanged: don't flood the channel
    last_viewers[str(story_id)] = n
    await notify(c.updates(story_id), dumps({"type": "presence", "viewers": n}))


async def presence_loop():
    while True:
        await asyncio.sleep(5)
        try:
            for room, conns in list(rooms.items()):
                if room == "home" or not conns:
                    continue
                await r.zadd(f"story:{room}:viewers", {conn.cid: time.time() for conn in conns.values()})
                await presence(room)
        except Exception as e:
            print(f"presence: {e!r}", flush=True)


@asynccontextmanager
async def lifespan(app):
    for _ in range(60):  # wait for PostgreSQL (containers start in any order)
        try:
            await db.open(wait=True, timeout=2)
            break
        except Exception:
            print("waiting for postgres...", flush=True)
            await asyncio.sleep(1)
    if ro:
        await ro.open(wait=False)  # min_size 0: connects on first use
    tasks = [asyncio.create_task(relay()), asyncio.create_task(presence_loop())]
    print(f"{INSTANCE} ready", flush=True)
    yield
    for t in tasks:
        t.cancel()
    await db.close()
    if ro:
        await ro.close()


app = FastAPI(title="StoryCloud API", lifespan=lifespan)


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
async def database_down(request: Request, exc):
    """A WRITE while the database primary is unreachable (failover in progress): say so clearly,
    "try again in a moment", instead of a 500."""
    return JSONResponse({"detail": "the database is failing over - reading still works, please retry in a few seconds"},
                        status_code=503, headers={"Retry-After": "5"})

# ---- metrics (Prometheus scrapes GET /metrics; the gateway/Ingress only route /api and /ws) ----
app.mount("/metrics", make_asgi_app())
metrics.SOCKETS.set_function(lambda: sum(len(conns) for conns in rooms.values()))


@app.middleware("http")
async def measure(request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = getattr(route, "path", None)  # the TEMPLATE, e.g. /api/stories/{story_id}: few label values
    if path and not request.url.path.startswith("/metrics"):
        metrics.REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        metrics.LATENCY.labels(path).observe(time.perf_counter() - started)
    return response


async def run(pool, sql, params, one):
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        if cur.description is None:
            return None
        return await (cur.fetchone() if one else cur.fetchall())


async def query(sql, params=(), one=False):
    return await run(db, sql, params, one)


async def read(sql, params=(), one=False):
    """A read-only query: the primary if it answers, otherwise any replica."""
    try:
        return await run(db, sql, params, one)
    except DB_DOWN:
        if ro is None:
            raise
        metrics.READ_ONLY.inc()
        return await run(ro, sql, params, one)


# ---- REST -------------------------------------------------------------------------------

@app.get("/api/health")
async def health():
    try:
        await r.ping()
        try:
            await query("SELECT 1", one=True)
            mode = "read-write"
        except DB_DOWN:
            if ro is None:
                raise
            await run(ro, "SELECT 1", (), True)
            mode = "read-only"  # the primary is down: still serve readers, from a replica
    except Exception as e:
        raise HTTPException(503, f"not ready: {e!r}")
    return {"ok": True, "instance": INSTANCE, "database": mode}


class NewUser(BaseModel):
    nickname: str = Field(min_length=2, max_length=30, pattern=r"^[\w .-]+$")


@app.post("/api/users")
async def get_or_create_user(body: NewUser):
    return await query(
        "INSERT INTO users (nickname) VALUES (%s) ON CONFLICT (nickname) "
        "DO UPDATE SET nickname = EXCLUDED.nickname RETURNING id, nickname", (body.nickname.strip(),), one=True)


@app.get("/api/agents")
async def list_agents():
    """Every live agent, from its heartbeat key (agent:<id>, 10 s expiry): role, node, model,
    what it's doing now, jobs done, last call time and speed. A dead agent drops out by itself."""
    keys = [k async for k in r.scan_iter("agent:*", count=500)]
    values = await r.mget(keys) if keys else []
    agents = [json.loads(v) for v in values if v]
    return sorted(agents, key=lambda a: (a["role"], a["id"]))


@app.get("/api/stories/{story_id}/rounds/{round_id}")
async def round_proposals(story_id: int, round_id: int):
    """Every proposal of one round (winner first, then by score, guardrail drops last) with
    each voter's score and reason - the audit trail of how a passage was chosen."""
    return await read(
        "SELECT agent_id, role, model, text, score, votes, status, reason, committed_version FROM proposals "
        "WHERE story_id = %s AND round_id = %s "
        "ORDER BY CASE status WHEN 'won' THEN 0 WHEN 'lost' THEN 1 ELSE 2 END, score DESC NULLS LAST, id",
        (story_id, round_id))


@app.get("/api/stories")
async def list_stories():
    return await read(
        "SELECT s.id, s.title, s.genre, s.status, s.version, s.max_passages, s.updated_at, "
        "u.nickname AS created_by FROM stories s LEFT JOIN users u ON u.id = s.created_by "
        "ORDER BY s.updated_at DESC LIMIT 100")


class NewStory(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    genre: str = Field(default="any", max_length=30)
    premise: str = Field(min_length=10, max_length=600)
    max_passages: int | None = Field(default=None, ge=1, le=200)   # None = no limit: runs until a reader finishes it
    user_id: int | None = None


@app.post("/api/stories", status_code=201)
async def create_story(body: NewStory):
    row = await query(
        "INSERT INTO stories (title, genre, premise, max_passages, created_by) VALUES (%s, %s, %s, %s, %s) "
        "RETURNING id, title, genre, status, version, max_passages, updated_at",
        (body.title, body.genre, body.premise, body.max_passages, body.user_id), one=True)
    await notify(c.updates(row["id"]), dumps({"type": "created", "story": row}))
    return row


async def snapshot(story_id):
    story = await read("SELECT id, title, genre, premise, status, version, max_passages, created_at "
                        "FROM stories WHERE id = %s", (story_id,), one=True)
    if story is None:
        return None
    passages = await read("SELECT version, text, agent_id, role, model, node, score, edited_by, round_id, created_at FROM passages "
                           "WHERE story_id = %s ORDER BY version", (story_id,))
    ideas = await read("SELECT i.id, i.text, i.votes, i.steer, u.nickname FROM ideas i LEFT JOIN users u ON u.id = i.user_id "
                        "WHERE i.story_id = %s AND i.status = 'open' ORDER BY i.steer DESC, i.votes DESC, i.id LIMIT 20", (story_id,))
    # the activity log lives in Redis (disposable, AP): if Redis is restarting, show the story without
    # it instead of failing the whole page - everything else here comes from PostgreSQL
    try:
        log = [json.loads(x) for x in reversed(await r.lrange(f"story:{story_id}:log", 0, 49))]
        awaiting = int(await r.get(f"story:{story_id}:awaiting") or 0)  # waiting for a reader after passage N
    except RedisError:
        log, awaiting = [], 0
    cast_rows = await read("SELECT id, name, description, personality, voice, goal, traits, created_by "
                            "FROM characters WHERE story_id = %s ORDER BY id", (story_id,))
    chat = await read("SELECT * FROM (SELECT id, author, role, text, intent, created_at FROM chat_messages "
                       "WHERE story_id = %s ORDER BY id DESC LIMIT 60) last ORDER BY id", (story_id,))
    return {"type": "snapshot", "story": story, "passages": passages, "ideas": ideas, "log": log,
            "cast": cast_rows, "chat": chat, "awaiting": awaiting, "served_by": INSTANCE}


@app.get("/api/stories/{story_id}")
async def get_story(story_id: int):
    snap = await snapshot(story_id)
    if snap is None:
        raise HTTPException(404, "no such story")
    return snap


class StatusChange(BaseModel):
    # "ending" = a reader pressed "Finish story": the agents write ONE last passage that resolves the
    # story, then it is 'finished'. "finished" = stop at once, no ending (tests and admin).
    status: Literal["running", "paused", "ending", "finished"]


@app.post("/api/stories/{story_id}/status")
async def set_status(story_id: int, body: StatusChange):
    # a story with no passages has nothing to end; a story already being ended can only be finished
    row = await query(
        "UPDATE stories SET status = CASE WHEN %s = 'ending' AND version = 0 THEN 'finished' ELSE %s END, "
        "updated_at = now() WHERE id = %s AND status <> 'finished' AND (status <> 'ending' OR %s = 'finished') "
        "RETURNING id, status", (body.status, body.status, story_id, body.status), one=True)
    if row is None:
        raise HTTPException(409, "story not found, already finished, or its ending is being written")
    if row["status"] in ("ending", "finished"):
        try:
            await r.delete(f"story:{story_id}:awaiting")  # don't wait for a steer any more
        except RedisError:
            metrics.REDIS_DOWN.inc()  # the orchestrator also stops waiting when it sees 'ending'
    await notify(c.updates(story_id), dumps({"type": "status", "story_id": story_id, "status": row["status"]}))
    return row


@app.post("/api/stories/{story_id}/continue")
async def let_agents_decide(story_id: int):
    """The story is waiting for its readers after a passage: "Let the agents decide" = carry on
    without a steer (the agents choose what happens next)."""
    await must_be_open(story_id)
    if await r.delete(f"story:{story_id}:awaiting"):
        await notify(c.updates(story_id), dumps({"type": "awaiting", "version": 0}))
    return {"ok": True}


class NewIdea(BaseModel):
    user_id: int | None = None      # optional: anyone can steer, even without a nickname
    text: str = Field(min_length=3, max_length=300)
    steer: bool = False             # True = "make this happen next" (used before suggestions)


async def must_be_open(story_id):
    """Finished stories are read-only: no more ideas or chat (nothing would ever use them)."""
    row = await query("SELECT status FROM stories WHERE id = %s", (story_id,), one=True)
    if row is None:
        raise HTTPException(404, "story not found")
    if row["status"] == "finished":
        raise HTTPException(409, "this story is finished")


@app.post("/api/stories/{story_id}/ideas", status_code=201)
async def add_idea(story_id: int, body: NewIdea):
    await must_be_open(story_id)
    row = await query(
        "INSERT INTO ideas (story_id, user_id, text, steer) VALUES (%s, %s, %s, %s) "
        "RETURNING id, text, votes, steer, (SELECT nickname FROM users WHERE id = %s) AS nickname",
        (story_id, body.user_id, body.text.strip(), body.steer, body.user_id), one=True)
    await notify(c.updates(story_id), dumps({"type": "idea", "idea": row}))
    return row


class ChatMessage(BaseModel):
    user_id: int | None = None
    text: str = Field(min_length=1, max_length=500)


@app.post("/api/stories/{story_id}/chat", status_code=201)
async def chat(story_id: int, body: ChatMessage):
    """A reader talks to the agents. The message is stored and shown to everyone at once; the
    HOST agent then works out what it means (a character fact, steering, a question...) and the
    orchestrator acts on it. Readers never fill in forms - they just chat."""
    await must_be_open(story_id)
    who = await query("SELECT nickname FROM users WHERE id = %s", (body.user_id,), one=True) if body.user_id else None
    author = who["nickname"] if who else "reader"
    msg = await query("INSERT INTO chat_messages (story_id, user_id, author, text) VALUES (%s, %s, %s, %s) "
                      "RETURNING id, author, role, text, intent, created_at",
                      (story_id, body.user_id, author, body.text.strip()), one=True)
    await notify(c.updates(story_id), dumps({"type": "chat", "message": msg}))
    # what the host needs to understand the message: the story so far and the cast
    story = await query("SELECT premise, version FROM stories WHERE id = %s", (story_id,), one=True)
    recent = await query("SELECT text FROM (SELECT version, text FROM passages WHERE story_id = %s "
                         "ORDER BY version DESC LIMIT 3) p ORDER BY version", (story_id,))
    cast_rows = await query("SELECT name, description, personality, goal, traits FROM characters "
                            "WHERE story_id = %s ORDER BY id", (story_id,))
    ctx = {"premise": story["premise"], "recent": [p["text"] for p in recent], "cast": cast_rows}
    try:
        await r.xadd(c.jobs("host"), {"kind": "chat", "story_id": story_id, "round": "chat",
                                      "base_version": story["version"], "message_id": msg["id"], "text": body.text.strip(),
                                      "user_id": body.user_id or "", "cast": dumps([ch["name"] for ch in cast_rows]),
                                      "context": dumps(ctx), "reply_to": c.CHAT_REPLIES}, maxlen=2000, approximate=True)
    except RedisError:
        # the message is saved; the orchestrator re-queues unanswered messages from PostgreSQL
        metrics.REDIS_DOWN.inc()
    return msg


class Vote(BaseModel):
    user_id: int


@app.post("/api/ideas/{idea_id}/vote")
async def vote(idea_id: int, body: Vote):
    async with db.connection() as conn, conn.transaction():
        cur = await conn.execute("INSERT INTO idea_votes (idea_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                                 (idea_id, body.user_id))
        if cur.rowcount == 0:
            raise HTTPException(409, "already voted")
        row = await (await conn.execute("UPDATE ideas SET votes = votes + 1 WHERE id = %s "
                                        "RETURNING id, story_id, votes", (idea_id,))).fetchone()
    await notify(c.updates(row["story_id"]), dumps({"type": "votes", "idea_id": idea_id, "votes": row["votes"]}))
    return row


# ---- WebSockets -------------------------------------------------------------------------

def join(ws, room):
    conn = Conn()
    rooms.setdefault(room, {})[ws] = conn
    return conn


async def serve(ws, conn):
    """Start the connection's single writer, then wait until the browser goes away."""
    writer = asyncio.create_task(conn.writer(ws))
    try:
        while True:
            await ws.receive_text()  # nothing expected from the browser; this waits for disconnect
    finally:
        writer.cancel()


@app.websocket("/ws/home")
async def ws_home(ws: WebSocket):
    await ws.accept()
    conn = join(ws, "home")
    try:
        await serve(ws, conn)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        rooms["home"].pop(ws, None)


@app.websocket("/ws/stories/{story_id}")
async def ws_story(ws: WebSocket, story_id: int):
    await ws.accept()
    room = str(story_id)
    # Join the room BEFORE taking the snapshot: updates that land in between wait in this
    # connection's queue and are sent AFTER the snapshot (the browser ignores versions it
    # already has). Nothing is missed, and only one task writes at a time.
    conn = join(ws, room)
    try:
        snap = await snapshot(story_id)
        if snap is None:
            await ws.close(code=4404)
            return
        await ws.send_text(dumps(snap))  # the writer isn't running yet, so this is safe
        await r.zadd(f"story:{story_id}:viewers", {conn.cid: time.time()})
        await presence(story_id, force=True)
        await serve(ws, conn)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        rooms[room].pop(ws, None)
        await r.zrem(f"story:{story_id}:viewers", conn.cid)
        await presence(story_id, force=True)
