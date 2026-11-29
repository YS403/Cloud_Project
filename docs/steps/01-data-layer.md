# Step 1: the data layer (PostgreSQL + Redis in Docker)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What was built

| File | Purpose |
|---|---|
| `docker-compose.yml` | Starts PostgreSQL and Redis, with health checks, volumes and restart rules |
| `db/init/01-schema.sql` | The tables; PostgreSQL runs it once, the first time its volume is empty |
| `.env` | The database password. It is kept out of the YAML and out of git (`.gitignore`) |
| `steps/step1-demo.sh` | The demo you watched |

Run it with: `docker compose up -d`, then `docker compose ps`. Stop it with `docker compose down`.
Add `-v` to also delete the data (careful).

## Concepts

**Image and container.** An image (`postgres:17-alpine`) is a read-only template: an OS layer plus the
program. A container is a running instance of it. You can delete and recreate containers freely.
`alpine` means a tiny Linux base (around 5 MB), so pulls are fast and there is less to attack.

**Volume.** A container's own filesystem disappears with it. A named volume (`pg-data`) is storage that
Docker manages separately and mounts in. Demo part 6 proved it: `down` deleted the containers, and
the story was still there after `up`. In Kubernetes the same idea is a PersistentVolumeClaim.

**Network and service discovery.** Compose creates a private network (`storycloud_default`). Its
built-in DNS resolves the service name `postgres` to the container's IP. Code connects to
`postgres:5432`, never to an IP address, because IPs change on every restart. Kubernetes does the
same with Services (`postgres.default.svc.cluster.local`).

**Not publishing ports.** There is no `ports:` entry, so Windows and the internet can't reach the
databases; only containers on the network can. This is the principle of least exposure. Only the
web app will publish a port.

**Health check.** Compose runs `pg_isready` and `redis-cli ping` every 3 s. "Up" only means the
process started; "healthy" means it answers. Later services will wait for `healthy` before they
start (`depends_on: condition: service_healthy`). In Kubernetes this becomes readiness and liveness
probes.

**Restart policy.** `unless-stopped` means Docker restarts a crashed container. This is the
simplest kind of self-healing. Kubernetes goes further and reschedules the container onto another
node.

**Configuration from the environment.** The password comes from `.env` through `${POSTGRES_PASSWORD}`.
This is the 12-factor app rule: keep config out of code. In Kubernetes it becomes a Secret.

## Why two databases

| | PostgreSQL | Redis |
|---|---|---|
| Role | Source of truth: stories, passages, ideas, users, story bible | Messenger: job queues, live updates, leases, drafts |
| Stored | On disk, in transactions (ACID) | In RAM. AOF logs writes to disk, but it is not the system of record |
| If wiped | Stories lost (so it needs backups and replicas later) | Nothing permanent lost; it is rebuilt from PostgreSQL |

*Later: the story bible was removed (decision #46). PostgreSQL got 2 synchronous replicas
(CloudNativePG), and Redis lost its disk on purpose (disposable); see [step 7](07-high-availability.md).*

## Consistency: the commit rule (demo part 4)

```sql
UPDATE stories SET version = version + 1 WHERE id = $story AND version = $base RETURNING version;
-- then, in the same transaction:
INSERT INTO passages (story_id, version, ...) VALUES ($story, $base + 1, ...);
```

This is **optimistic concurrency control (compare-and-set)**. A writer says "I based my work on
version 7". If someone else has already moved the story to 8, the `UPDATE` matches 0 rows, and
the proposal is rejected as stale. It takes no locks while agents are thinking (and an LLM call
takes seconds), only a single atomic check at commit time. The `PRIMARY KEY (story_id, version)`
is a second guard: the database refuses a duplicate passage number even if the code has a bug.

Words to research for the report: ACID, optimistic vs pessimistic locking, linearizability,
"single source of truth", CAP (this choice means the committed story is CP).

## Redis features used later

- **Pub/Sub** (demo part 5): instant broadcast, fire-and-forget. Listeners that are offline miss
  messages. Used for live updates; a reconnecting browser reloads the state from PostgreSQL.
- **Streams + consumer groups**: a stored queue. Each job goes to one agent in the group, and it
  stays *pending* until acknowledged (`XACK`). If an agent dies, another can claim its pending jobs
  (`XAUTOCLAIM`). This is at-least-once delivery.

## Things to think about (good for the report's critical evaluation)

- PostgreSQL is now a single point of failure. Fix it later with a streaming replica, or the
  CloudNativePG operator on Kubernetes. Synchronous vs asynchronous replication is a CAP choice.
- The Redis AOF setting: `everysec` (the default) can lose up to 1 s of queued jobs in a crash.
  That's fine here, because the orchestrator re-sends work for a round that times out.
- Commands to try yourself:
  - `docker compose exec postgres psql -U storycloud -d storycloud`
  - `docker compose exec redis redis-cli`
  - `docker compose logs -f`
  - `docker stats`
