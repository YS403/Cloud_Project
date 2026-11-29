# Step 2: agents and the orchestrator (mock LLM)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What was built

| File | Purpose |
|---|---|
| `Dockerfile` | Builds ONE image (`storycloud:dev`) used by every Python service |
| `app/common.py` | The contracts: Redis key and stream names, connecting, the live log |
| `app/llm.py` | The only place that calls a model: `mock` now, `ollama` in step 4 |
| `app/agent.py` | A stateless agent; `AGENT_ROLE=plot` or `critic` decides its job |
| `app/store.py` | PostgreSQL: story context, and the compare-and-set commit |
| `app/orchestrator.py` | Runs rounds for every running story, in parallel |
| `app/cli.py` | Admin tool (new / list / show / pause / resume) until the web app exists |
| `steps/step2-demo.sh` | The demo |

## One round, step by step

```
orchestrator                    Redis                         agents
     |  read context + version v from PostgreSQL
     |-- XADD jobs:plot x2 --------->|  (consumer group "agents")
     |                               |---- job ---------------> plot-agent A
     |                               |---- job ---------------> plot-agent B
     |                               |<--- XADD round:N:replies (proposal) -- A, B
     |<-- XREAD round:N:replies -----|
     |-- XADD jobs:critic x2 ------->|---- jobs --------------> critic agents
     |<-- votes ---------------------|<--- XADD round:N:replies (vote) ------
     |  pick the best average score
     |  COMMIT in PostgreSQL: UPDATE ... WHERE version = v  (+ INSERT passage)
     |-- PUBLISH story:1:updates --->|  (viewers, step 3)
```

## Concepts

**One image, many roles.** The orchestrator and both agent types run the same image with a
different `command` or `AGENT_ROLE`. That means one build, one thing to scan for vulnerabilities,
and one version to roll out. Configuration comes from environment variables (12-factor).

**Stateless services.** An agent remembers nothing between jobs: the context comes in the
message, and the result goes out on `reply_to`. That is why `--scale plot-agent=3` just works, and
why a killed agent loses nothing. State lives in PostgreSQL (permanent) and Redis (in flight).

**Agents don't touch PostgreSQL.** Only the orchestrator does. 50 agent pods would otherwise mean
50+ database connections (the PostgreSQL default limit is 100). It also keeps agents simple: they
need only Redis and the model. The orchestrator uses a **connection pool** of at most 5 reused
connections.

**Consumer groups = load balancing.** All plot agents read `jobs:plot` as the group `agents`.
Redis gives each job to exactly ONE member. Adding members adds throughput, with no
configuration change. This is the competing-consumers pattern.

**Reply-to pattern.** Each job says where to send the answer (`round:N:replies`). The
orchestrator listens on one small stream per round instead of filtering one huge stream. The
stream expires 60 s after the round.

**At-least-once delivery.** A job stays *pending* until the agent sends `XACK`. If an agent dies
holding a job, another agent claims it after 30 s idle (`XAUTOCLAIM`, demo part 9). The flip side:
a job could occasionally be done twice. That's harmless here, because the orchestrator only waits
for the replies it needs and the commit is protected by the version check (idempotent outcome).

**Stale-work check (agents adapt).** Each job carries `base_version`. If the story has already
moved on (`story:<id>:version` in Redis), the agent skips the job instead of wasting model time.

**Timeouts and graceful degradation.** The orchestrator never waits forever: 30 s for proposals
and 30 s for votes. With no critics alive (demo part 8) it **refuses to commit unreviewed text**.
This is a deliberate choice of quality and consistency over availability; the alternative (commit
anyway) is a trade-off worth discussing.

**Commit first, then publish.** The Redis update is sent only after PostgreSQL accepted the
commit, so viewers never see a passage that might be rolled back. If the publish is lost, the
data is still safe in PostgreSQL, and viewers reload it.

**Parallel rounds.** Each running story gets a thread, so a slow story doesn't block others
(demo part 10). A limit (`MAX_PARALLEL_ROUNDS=8`) stops the orchestrator from swamping the
agents. That is a simple form of back-pressure.

## Known weak points (fixed in later steps; good for critical evaluation)

- **One orchestrator is a single point of failure.** Step 7 adds leader election or per-story leases.
  *(Done: per-story leases, 2 orchestrators; a dead one's stories move in <=15 s, measured 16 s on
  Azure. See [step 7](07-high-availability.md).)*
- **Dead agents stay listed as consumers** in `XINFO GROUPS`. This is harmless, but they should be
  cleaned up (`XGROUP DELCONSUMER`).
- **The critic is a single judge.** Step 5 lets other agent types vote too.
- **The mock text repeats.** That's expected; step 4 brings the real model.

## Commands to try

```bash
docker compose up -d --scale plot-agent=4
docker compose logs -f plot-agent
docker compose kill plot-agent
docker compose exec redis redis-cli XINFO GROUPS jobs:critic
docker compose exec redis redis-cli XPENDING jobs:plot agents
docker compose run --rm --no-deps orchestrator python -m app.cli list
```

The last command runs the admin tool in a throwaway container. `--rm` deletes it afterwards, and
`--no-deps` means "don't start the databases again".
