"""Small admin tool until the web app exists (step 3).

  python -m app.cli new "Title" "Premise of the story" [max_passages]
  python -m app.cli list
  python -m app.cli show <story id>
  python -m app.cli pause|resume <story id>
"""
import sys

from . import store


def main(args):
    db = store.pool()
    cmd = args[0] if args else "list"
    with db.connection() as conn:
        if cmd == "new":
            title, premise = args[1], args[2]
            limit = int(args[3]) if len(args) > 3 else 40
            (sid,) = conn.execute("INSERT INTO stories (title, premise, max_passages) VALUES (%s, %s, %s) "
                                  "RETURNING id", (title, premise, limit)).fetchone()
            print(f"created story {sid}")
        elif cmd == "list":
            for row in conn.execute("SELECT id, title, status, version, max_passages FROM stories ORDER BY id"):
                print("%3d  %-30s %-9s %d/%d passages" % row)
        elif cmd == "show":
            title, premise = conn.execute("SELECT title, premise FROM stories WHERE id = %s", (args[1],)).fetchone()
            print(f"# {title}\n\n({premise})\n")
            for v, text, agent, score in conn.execute(
                    "SELECT version, text, agent_id, score FROM passages WHERE story_id = %s ORDER BY version", (args[1],)):
                print(f"[v{v} {agent} score {score}] {text}")
        elif cmd in ("pause", "resume"):
            status = "paused" if cmd == "pause" else "running"
            conn.execute("UPDATE stories SET status = %s WHERE id = %s AND status <> 'finished'", (status, args[1]))
            print(f"story {args[1]} {status}")
        else:
            print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
