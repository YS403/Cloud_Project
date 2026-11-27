# Step 3a: the API service (FastAPI: REST + WebSockets)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What was built

| File | Purpose |
|---|---|
| `app/api.py` | The API: REST endpoints for actions, WebSockets for live updates |
| `app/watch.py` | A terminal "browser": connects to a story's WebSocket and prints what arrives |
| `steps/step3a-launch.sh` | Opens the demo: a driver pane plus two viewers on different API copies |
| `docker-compose.yml` | New `api` service, with a health check, published on localhost:8000-8001 *for now* |

Try the interactive docs at **http://localhost:8000/docs**. FastAPI generates them from the code
(the OpenAPI standard).

## REST vs WebSocket: why both

| | REST (HTTP) | WebSocket |
|---|---|---|
| Shape | The browser asks, the server answers, the connection is done | One connection stays open, and either side can send at any time |
| Used for | **Actions**: create a story, post an idea, vote, pause | **Live updates**: new passages, ideas, votes, viewer count |
| Why | Simple, cacheable, easy to test with curl, clear status codes (201 created, 404, 409 conflict, 422 invalid) | The server can *push*; no polling every second |

## Concepts

**Async server.** FastAPI runs on **uvicorn**, an ASGI server. One process handles thousands of
open WebSockets, because waiting connections cost almost nothing (an event loop, not a thread
per user). That's why the database driver here is the *async* psycopg pool.

**Stateless API = horizontally scalable.** No story data lives in an API copy's memory. A new
viewer gets a **snapshot** from PostgreSQL; after that, **updates** come from Redis. Demo
part 1 runs two copies, and Alice and Bob on different copies see identical updates. This is what
lets the system "appear as one unified service".

**Fan-out with one subscription per instance.** Each API copy holds ONE Redis pattern
subscription (`PSUBSCRIBE story:*:updates`) and forwards each message to its local sockets in that
story's "room". 5,000 viewers on one copy still means 1 Redis connection, not 5,000.

**Snapshot + updates (and the race between them).** On connect, the socket joins the room
*before* the snapshot is read. An update that lands in between therefore arrives twice rather
than never, and the client drops versions it already has. "Duplicate rather than lose, then
de-duplicate" is the same at-least-once idea as the job queue in step 2.

**Presence across instances.** "Viewers now: 2" counts sockets on *all* copies: a Redis sorted
set of connection ids scored by last-seen time. Each copy refreshes its entries every 5 s. If a
copy crashes, its entries stop being refreshed and expire after 20 s. This is a **heartbeat /
TTL** pattern again, like the agent heartbeats.

**Validation at the edge.** Pydantic models (`NewStory` etc.) check lengths and types *before*
any SQL runs. Bad input gets a 422 with a precise message (demo part 4). The database's own
`CHECK` constraints are a second line of defence (defence in depth).

**Idempotent voting.** `PRIMARY KEY (idea_id, user_id)` plus `ON CONFLICT DO NOTHING`: a second
vote changes nothing and returns 409. The vote insert and the counter update run in **one
transaction**, so the count can never drift from the real votes.

**Health endpoint.** `/api/health` checks Redis AND PostgreSQL and returns 503 if either is down.
Compose uses it now; in Kubernetes it becomes the **readiness probe**, so a copy that can't
reach the database gets no traffic.

**Failure and reconnect (demo part 8).** Killing api-2 drops Bob, while Alice is unaffected.
Bob reconnects, and the snapshot fills in everything he missed. Live updates are fire-and-forget
(Pub/Sub), so *recovery comes from the source of truth*, not from replaying messages.

## Ports: why 8000-8001, and why it's temporary

`127.0.0.1:8000-8001:8000` publishes each copy on its own localhost port, so you can call them
directly. `127.0.0.1` means only this PC can reach them. In step 3c the **gateway** becomes the
single entry point; the API then publishes no port at all, and the gateway load-balances across
however many copies run.

## Weak points to discuss

- With no gateway yet, a client is pinned to one copy and must find another itself (fixed in 3c).
- There's no real authentication (nicknames only), so `user_id` is trusted. That's acceptable
  for a coursework prototype, but say so in the report. The real fix is sessions or JWT.
- Pub/Sub messages sent while an API copy is restarting are lost *for its viewers*. The fix is
  the reconnect plus snapshot shown above.

## Commands to try

```bash
curl -s localhost:8000/api/stories
curl -s localhost:8000/api/stories/1
docker compose up -d --scale api=3      # fails: only 2 ports in the range (a lesson in itself)
docker compose logs -f api
```
