"""A terminal 'viewer': connects to a story's WebSocket like a browser would and prints updates.

  python -m app.watch <story id> [name] [api host]
"""
import json
import sys

from websockets.sync.client import connect

GREEN, GREY, CYAN, OFF = "\033[1;32m", "\033[90m", "\033[1;36m", "\033[0m"


def main(story_id, name="viewer", host="api:8000"):
    with connect(f"ws://{host}/ws/stories/{story_id}") as ws:
        print(f"{CYAN}[{name}] connected{OFF}", flush=True)
        version, viewers = 0, None
        for raw in ws:
            m = json.loads(raw)
            kind = m["type"]
            if kind == "snapshot":
                version = m["story"]["version"]
                print(f"{CYAN}[{name}] snapshot from {m['served_by']}: '{m['story']['title']}', "
                      f"{len(m['passages'])} passages, now at v{version}{OFF}")
            elif kind == "commit":
                if m["version"] <= version:
                    continue  # already have it (it was in the snapshot too)
                version = m["version"]
                print(f"{GREEN}[{name}] v{version} by {m['author']} (score {m['score']}):{OFF} {m['text']}")
            elif kind == "presence":
                if m["viewers"] == viewers:
                    continue
                viewers = m["viewers"]
                print(f"{GREY}[{name}] viewers now: {m['viewers']}{OFF}")
            elif kind == "log":
                print(f"{GREY}[{name}] log: {m['text']}{OFF}")
            else:
                print(f"{GREY}[{name}] {kind}: {json.dumps({k: v for k, v in m.items() if k != 'type'})}{OFF}")
            sys.stdout.flush()


if __name__ == "__main__":
    main(*sys.argv[1:])
