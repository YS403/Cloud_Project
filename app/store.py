"""PostgreSQL access: reading story context and committing passages."""
import time

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import common as c

RECENT = 6  # how many recent passages agents see (small models have small context windows)


def pool():
    """A small pool of reusable connections (opening one costs a few ms and server memory)."""
    # check=: test a connection before handing it out, so after a database FAILOVER (the old primary's
    # connections are dead) the pool reconnects through the Service to the NEW primary instead of failing
    p = ConnectionPool(c.DATABASE_URL, min_size=1, max_size=5, open=False, timeout=10,
                       check=ConnectionPool.check_connection)
    for _ in range(60):
        try:
            p.open(wait=True, timeout=2)
            return p
        except Exception:
            print("waiting for postgres...", flush=True)
            time.sleep(1)
    raise SystemExit("postgres not reachable")


def running_stories(db):
    with db.connection() as conn:
        return conn.execute(
            "SELECT id FROM stories WHERE status IN ('running', 'ending') AND (max_passages IS NULL OR version < max_passages) "
            "ORDER BY id"
        ).fetchall()


def context(db, story_id):
    """Everything an agent needs to write the next passage, plus the version it is based on.
    final = this passage ENDS the story (a reader pressed "Finish story", or it is the last of a
    fixed length), so the writers resolve it instead of carrying on."""
    with db.connection() as conn:
        premise, version, status, max_passages = conn.execute(
            "SELECT premise, version, status, max_passages FROM stories WHERE id = %s", (story_id,)).fetchone()
        recent = conn.execute(
            "SELECT text, role FROM (SELECT version, text, role FROM passages WHERE story_id = %s "
            "ORDER BY version DESC LIMIT %s) last ORDER BY version", (story_id, RECENT)).fetchall()
    return version, {"premise": premise, "recent": [t for t, _ in recent], "recent_roles": [ro for _, ro in recent],
                     "cast": cast(db, story_id),
                     "final": status == "ending" or (max_passages is not None and version + 1 >= max_passages)}


# ---- the cast (character sheets) ---------------------------------------------------------

CAST_COLUMNS = "id, name, description, personality, voice, goal, traits, created_by"


def cast(db, story_id):
    with db.connection() as conn:
        rows = conn.execute(f"SELECT {CAST_COLUMNS} FROM characters WHERE story_id = %s ORDER BY id",
                            (story_id,)).fetchall()
    keys = CAST_COLUMNS.split(", ")
    return [dict(zip(keys, row)) for row in rows]


def add_characters(db, story_id, characters, created_by):
    """Create the NEW characters only (a name that already exists is left alone). Returns their names."""
    added = []
    with db.connection() as conn, conn.transaction():
        for ch in characters:
            row = conn.execute(
                "INSERT INTO characters (story_id, name, description, personality, voice, goal, created_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (story_id, lower(name)) DO NOTHING RETURNING name",
                (story_id, ch["name"], ch["description"], ch["personality"], ch["voice"], ch["goal"], created_by)
            ).fetchone()
            if row:
                added.append(row[0])
    return added


def lock_traits(db, story_id, name, traits, source="reader"):
    """Set LOCKED traits on a character (creating the character if the reader names a new one).
    The JSONB merge (||) keeps other traits; a trait with the same key is replaced."""
    patch = {t["key"]: {"value": t["value"], "locked": True, "source": source} for t in traits}
    with db.connection() as conn, conn.transaction():
        row = conn.execute(
            "UPDATE characters SET traits = traits || %s, updated_at = now() "
            "WHERE story_id = %s AND lower(name) = lower(%s) RETURNING name",
            (Jsonb(patch), story_id, name)).fetchone()
        if row:
            return row[0], False
        row = conn.execute(
            "INSERT INTO characters (story_id, name, traits, created_by) VALUES (%s, %s, %s, %s) RETURNING name",
            (story_id, name, Jsonb(patch), f"a {source} (chat)")).fetchone()
        return row[0], True


def claim_chat(db, message_id, intent):
    """FENCE for a side effect: mark a reader's message as answered, exactly once. A message can be
    handled twice (re-queued after Redis lost its job, or a job redelivered); only the call that
    flips intent from NULL wins, so the host never replies twice or creates a character twice."""
    with db.connection() as conn:
        return conn.execute("UPDATE chat_messages SET intent = %s WHERE id = %s AND intent IS NULL RETURNING id",
                            (intent, message_id)).fetchone() is not None


def unanswered_chats(db, older_than=120, limit=20):
    """Readers' messages with no answer after `older_than` seconds (their job was lost, e.g. Redis
    was wiped) in stories that are still open."""
    with db.connection() as conn:
        return conn.execute(
            "SELECT m.id, m.story_id, m.user_id, m.text, s.version FROM chat_messages m JOIN stories s ON s.id = m.story_id "
            "WHERE m.role IS NULL AND m.intent IS NULL AND s.status <> 'finished' "
            "AND m.created_at < now() - make_interval(secs => %s) AND m.created_at > now() - interval '1 day' "
            "ORDER BY m.id LIMIT %s", (older_than, limit)).fetchall()


def add_chat(db, story_id, author, text, role=None, intent=None, user_id=None):
    with db.connection() as conn:
        row = conn.execute(
            "INSERT INTO chat_messages (story_id, user_id, author, role, text, intent) VALUES (%s, %s, %s, %s, %s, %s) "
            "RETURNING id, author, role, text, intent, created_at",
            (story_id, user_id, author, role, text[:600], intent)).fetchone()
    return dict(zip(["id", "author", "role", "text", "intent", "created_at"], row))


def top_idea(db, story_id):
    """The next reader idea to use, or None: (id, text, steer).
    Steering ideas (typed while paused: "make this happen next") come first, oldest first;
    then ordinary suggestions by upvotes."""
    with db.connection() as conn:
        return conn.execute(
            "SELECT id, text, steer FROM ideas WHERE story_id = %s AND status = 'open' "
            "ORDER BY steer DESC, votes DESC, id LIMIT 1", (story_id,)).fetchone()


def commit(db, story_id, base_version, passage, idea_id=None, final=False):
    """Compare-and-set: add the passage only if the story is still at base_version.
    final=True (the passage was written as the ending) and the story is 'ending' -> 'finished'.
    A normal passage that lands after "Finish story" was pressed is kept, and the story stays
    'ending', so the NEXT round writes the real ending.

    Returns (new version, new status), or None if someone else committed first (stale proposal).
    Everything runs in ONE transaction: the version bump, the passage, and marking the reader's
    idea as used all happen together, or none of them do.
    """
    with db.connection() as conn, conn.transaction():
        row = conn.execute(
            "UPDATE stories SET version = version + 1, updated_at = now(), "
            "status = CASE WHEN version + 1 >= max_passages OR (status = 'ending' AND %s) "  # NULL max = no limit
            "THEN 'finished' ELSE status END "
            "WHERE id = %s AND version = %s AND status IN ('running', 'ending') RETURNING version, status",
            (final, story_id, base_version)).fetchone()
        if row is None:
            return None
        conn.execute(
            "INSERT INTO passages (story_id, version, text, agent_id, role, model, node, score, round_id, edited_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (story_id, row[0], passage["text"], passage["author"], passage["role"], passage.get("model"),
             passage.get("node"), passage.get("score"), passage.get("round"), passage.get("edited_by")))
        if idea_id:
            conn.execute("UPDATE ideas SET status = 'used', used_in_version = %s WHERE id = %s AND status = 'open'",
                         (row[0], idea_id))
        return row[0], row[1]


def version(db, story_id):
    """The story's committed version (a cheap read, no context)."""
    with db.connection() as conn:
        row = conn.execute("SELECT version FROM stories WHERE id = %s", (story_id,)).fetchone()
    return row[0] if row else None


def status(db, story_id):
    """(status, version, max_passages) - max_passages None = the story has no length limit."""
    with db.connection() as conn:
        return conn.execute("SELECT status, version, max_passages FROM stories WHERE id = %s", (story_id,)).fetchone()


def set_status(db, story_id, new_status):
    with db.connection() as conn:
        return conn.execute("UPDATE stories SET status = %s, updated_at = now() WHERE id = %s AND status = 'running' "
                            "RETURNING id", (new_status, story_id)).fetchone() is not None


def unread_chat(db, story_id):
    """Has a reader sent a message the host hasn't read yet? (then a steer may be on its way)"""
    with db.connection() as conn:
        return conn.execute("SELECT 1 FROM chat_messages WHERE story_id = %s AND role IS NULL AND intent IS NULL "
                            "AND created_at > now() - interval '2 minutes' LIMIT 1", (story_id,)).fetchone() is not None


def max_round_id(db):
    """The highest round id ever used (Redis' round counter restarts from here if Redis is emptied)."""
    with db.connection() as conn:
        return conn.execute("SELECT GREATEST((SELECT COALESCE(MAX(round_id), 0) FROM proposals), "
                            "(SELECT COALESCE(MAX(round_id), 0) FROM passages))").fetchone()[0]


def record_proposals(db, story_id, round_id, base_version, rows, committed_version=None):
    """Save every proposal of a round (won / lost / dropped) with its votes - the audit trail."""
    with db.connection() as conn, conn.transaction():
        for p in rows:
            conn.execute(
                "INSERT INTO proposals (story_id, round_id, base_version, agent_id, role, model, text, score, "
                "votes, status, reason, committed_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (story_id, round_id, base_version, p["author"], p["role"], p.get("model"), p["text"], p.get("score"),
                 Jsonb(p.get("votes", [])), p["status"], p.get("reason"),
                 committed_version if p["status"] == "won" else None))


def add_idea(db, story_id, text, steer=False, user_id=None):
    with db.connection() as conn:
        row = conn.execute(
            "INSERT INTO ideas (story_id, user_id, text, steer) VALUES (%s, %s, %s, %s) "
            "RETURNING id, text, votes, steer", (story_id, user_id, text[:300], steer)).fetchone()
    return dict(zip(["id", "text", "votes", "steer"], row))
