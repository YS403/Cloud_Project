"""Shared contracts: the names and message formats every service agrees on.

Redis (the messenger):
  jobs:<role>                stream per agent role, consumer group "agents"  (work queue)
  jobs:persona:<char id>     one character's OWN queue, read by that character's own pod (Kubernetes)
  round:<id>:replies         stream the agents answer on for one round       (reply-to)
  story:<id>:version         cached copy of the committed version (agents use it to skip stale jobs)
  story:<id>:updates         pub/sub channel: commits and log lines, pushed live
  story:<id>:log             the last 50 log lines, for viewers who join later
  agent:<id>                 heartbeat with a 10 s expiry (who is alive, on which node)

PostgreSQL (the source of truth): see db/init/01-schema.sql.
"""
import json
import os
import socket
import time

import redis

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://storycloud@postgres:5432/storycloud")
# optional: any database copy, replicas included (CloudNativePG's "-r" Service). While the primary is
# down (a failover takes ~10-30 s) the API still SERVES READS from here; writes wait for the new primary.
DATABASE_RO_URL = os.getenv("DATABASE_RO_URL", "")
NODE = os.getenv("NODE_NAME", socket.gethostname())  # Kubernetes will pass the real node name

GROUP = "agents"
ROLES = ("plot", "character", "dialogue", "editor", "critic", "host", "persona")
WRITERS = ("plot", "character", "dialogue")  # roles that write passages
CAST_REPLIES = "cast:replies"    # character agent: new characters for the cast
CHAT_REPLIES = "chat:replies"    # host agent: its reading of a reader's chat message


def alive():
    """Touch /tmp/alive. Workers have no web endpoint, so Kubernetes' liveness probe checks that
    this file is fresh; a stuck process stops touching it and gets restarted."""
    try:
        with open("/tmp/alive", "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def jobs(role):
    return f"jobs:{role}"


def persona_jobs(character_id):
    """The queue of ONE character's own agent (phase 2: a Deployment per character)."""
    return f"jobs:persona:{character_id}"


def version_key(story_id):
    return f"story:{story_id}:version"


def updates(story_id):
    return f"story:{story_id}:updates"


def connect_redis():
    """Connect to Redis, waiting until it answers (containers start in any order)."""
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    for _ in range(60):
        try:
            r.ping()
            return r
        except redis.ConnectionError:
            print("waiting for redis...", flush=True)
            time.sleep(1)
    raise SystemExit("redis not reachable")


def ensure_groups(r):
    """Create each role's job stream and consumer group if they don't exist yet."""
    for role in ROLES:
        ensure_group(r, jobs(role))


def ensure_group(r, stream):
    """Create one job stream and its consumer group if they don't exist yet."""
    try:
        r.xgroup_create(stream, GROUP, id="0", mkstream=True)
    except redis.ResponseError as e:
        if "BUSYGROUP" not in str(e):  # BUSYGROUP = it already exists, which is fine
            raise


def log(r, story_id, text):
    """A line for the story's live log: printed, kept (last 50) and pushed to viewers."""
    msg = json.dumps({"type": "log", "t": round(time.time(), 3), "text": text})
    pipe = r.pipeline()  # one round trip for all three commands
    pipe.lpush(f"story:{story_id}:log", msg)
    pipe.ltrim(f"story:{story_id}:log", 0, 49)
    pipe.publish(updates(story_id), msg)
    pipe.execute()
    print(f"[story {story_id}] {text}", flush=True)
