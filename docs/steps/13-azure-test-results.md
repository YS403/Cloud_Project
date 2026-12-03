# Step 13: test results on Azure (evidence for Task 4 and the report)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber). The
> numbers and tables are measurements: cite them, and describe them in your own words.

All tests ran on 3 December 2026 against the Azure deployment (3 x B2s_v2 VMs in Denmark East,
MicroK8s, public IP <public-ip>), with the real model (`gemma3:1b` on CPU) unless stated.

| # | What the brief asks | Test | Result |
|---|---|---|---|
| 1 | Agents across multiple nodes | pod placement + story traces | 22 pods over 3 nodes; one story's passages written on node2 and node3, polished on node2 |
| 2 | Concurrent and new users in sync | `tools/sync_test.mjs` | 3 readers on 3 different API copies, all identical to the database; spread 0-1 ms |
| 3 | Dynamic scaling | 5 stories at once + replica watcher | plot 1->3 in about 30 s; critic, character, dialogue 1->3; editor 1->2; back down when idle |
| 4 | Resource monitoring | public Grafana + queries during the tests | every panel had data; see the numbers below |
| 5 | Fault tolerance | `tools/failover_test.py` (5 scenarios) + a whole VM switched off | 0 failed requests for 4 scenarios; database failover 24 s of no writes; whole-node loss: see section 5 |
| 6 | Performance | k6 with 100 and 300 readers | 0 failed HTTP requests; p95 46-48 ms |
| 7 | CAP | database failover (writes refused, reads from a replica) | measured in sections 5a and 5b |

## 1. Agents across nodes

```
node1: api, character-agent, critic-agent, dialogue-agent, grafana, ollama, orchestrator, pg-3, web     (9 pods)
node2: api, editor-agent, host-agent, ollama, pg-2, web                                                  (6 pods)
node3: api, ollama, orchestrator, pg-1, plot-agent, prometheus, redis                                     (7 pods)
```
Each node runs its own model server (Ollama DaemonSet), its own API copy and one PostgreSQL
instance. Under load (section 3) KEDA's new agent copies spread over all three nodes.

## 2. Concurrent and late-joining readers (`node tools/sync_test.mjs --base http://<public-ip>`)

Story 68, 3 passages. Readers A and B watched from the start; reader C joined after passage 1.
Reader A steered once ("Omar finds a hidden key under the floorboards"), then pressed "Let the
agents decide".

| Reader | API copy | Passages | Live drafts seen | Reconnects | vs database |
|---|---|---|---|---|---|
| A | api-...-6jx2v | 3/3 | 469 | 0 | identical |
| B | api-...-tbcfn | 3/3 | 469 | 0 | identical |
| C (late) | api-...-j5xt5 | 3/3 | 397 | 0 | identical |

- Sync spread (how far apart the readers got each new passage): v1 0 ms, v2 1 ms, v3 1 ms.
- The three readers were on **three different API copies**: Redis Pub/Sub delivers every update
  to every copy, so it doesn't matter which copy a reader is connected to.
- The steer appears in passage 2.

**An open question.** In the first run (story 62) all three connections were closed by the server
at +161 s, during a busy round; the story itself finished normally. It did not happen again in two
long checks (400 s quiet and 360 s with about 140 drafts, from this PC and from inside Azure) or
in the re-run. The browser UI reconnects and reloads the snapshot, so a reader loses nothing; the
test now does the same and counts reconnects.

## 3. Dynamic scaling (5 stories started at 11:40:02)

Replicas (ready/desired), sampled every 15 s on node1:

| Time | plot | critic | character | dialogue | editor | host | agent pods per node |
|---|---|---|---|---|---|---|---|
| 11:40:01 | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 3 / 2 / 1 |
| 11:40:33 | **3/3** | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 4 / 3 / 1 |
| 11:41:36 | 3/3 | **3/3** | **3/3** | 1/1 | 1/1 | 1/1 | 4 / 5 / 3 |
| 11:42:24 | 3/3 | 3/3 | 3/3 | 2/2 | **2/2** | 1/1 | 5 / 5 / 4 |
| 11:44:31 | 3/3 | 3/3 | 3/3 | **3/3** | 2/2 | 1/1 | 5 / 6 / 4 |
| 11:45:35 | 3/3 | 2/2 | 3/3 | 3/3 | 2/2 | 1/1 | scaling down as queues empty |
| 11:47:10 | 3/3 | 2/2 | 2/2 | 1/1 | 1/1 | 1/1 | 4 / 3 / 3 |

- Each role scales on its OWN queue (KEDA asks Prometheus for that role's waiting jobs), so roles
  grow in the order their work arrives: plot first (every story starts with a plot round), voters
  next, then dialogue.
- 4 of the 5 stories finished their 3 passages in 509-770 s, all running at the same time.
- Monitoring at the peak: 5 running stories, 8 jobs waiting, round time p50 138-150 s and p95
  177-246 s, model speed about 10.7 tokens/s per plot call, Ollama using 1.5 CPU cores in total.

**What limits it:** the model on CPU. More agent copies add parallel *jobs*, but each node has one
model server with 2 vCPUs, so the CPU was only partly used by more copies; more nodes (or a GPU)
are what add inference capacity (step 4: about 7x faster on a GPU).

## 4. Monitoring

The dashboard is public and read-only at http://<public-ip>/grafana/ (step 9). Numbers read
from it during the tests are quoted in sections 3, 5 and 6. Visitors can't edit (an anonymous
edit attempt got 403); Prometheus stays private.

## 5. Fault tolerance

### 5a. One part at a time (`failover_test.py`, run on node1, a story running in the background)

A probe reads (`GET /api/stories`) and writes (`POST /api/users`) every 0.5 s through the Ingress.

| Killed | Failed reads | Failed writes | What happened |
|---|---|---|---|
| 1 of 3 API pods | 0 / 201 | 0 / 201 | the other two copies served everything |
| 1 of 2 orchestrators | 0 / 202 | 0 / 202 | the other took over its stories |
| every plot-agent pod | 0 / 202 | 0 / 202 | replaced by the Deployment |
| Redis (comes back empty) | 0 / 201 | 0 / 201 | health "down" for about 4 s, then rebuilt |
| PostgreSQL PRIMARY pod | 1 / 156 (6 s) | 7 / 156 (24 s) | **pg-1 -> pg-2 promoted automatically**; 3/3 healthy again |

The background story (69, 6 passages) **finished** while these parts were being killed.

The database result is the CP side of CAP: for about 24 s the system **refused writes** rather than
risk two primaries; reads kept working. On local MicroK8s the same test showed 0 failures (faster
machines, the 3 s pool wait covered the promotion); on Azure it took longer.

### 5b. A whole VM switched off (node2: database primary pg-2, editor, host agent)

`az vm deallocate` at 12:51:53, with a prober on node1 (a read and a write every second).

| Time after the VM went | What happened |
|---|---|
| 0 s | reads and writes fail (requests to the dead node time out) |
| about 113 s | Kubernetes marks node2 **Unknown**; CloudNativePG promotes **pg-1** |
| 131 s | reads back, in **read-only** mode (served from a replica) |
| 139 s | writes back on 2 of the 3 API copies |
| 8+ min | one API copy (on node3) **stuck in read-only**: about 1 write in 3 failed |

Totals over 15 minutes: reads 35 / 902 failed, writes **286 / 902** failed. The story (70, 6
passages) still **finished**. The cluster's own control commands also stalled for about 100 s:
MicroK8s' datastore had lost one of its 3 voters and had to settle on a leader first.

**Why the API copy got stuck (two causes):**

1. **A vanished machine never answers.** A deleted pod's node answers "connection refused" at
   once; a switched-off VM answers nothing. With no timeouts set, a connection attempt waited about
   130 s and an open connection up to about 15 minutes (Linux TCP retries).
2. **Liveness checked the database.** While the database was failing over, Kubernetes thought the
   API itself was broken and restarted it. The restarted copy built its connection pool while the
   old primary was unreachable; the pool hung, then stopped retrying, and stayed read-only after
   the new primary was ready.

**The fixes:**

| Fix | Where |
|---|---|
| Fail fast: 3 s connect timeout, TCP keepalives, `tcp_user_timeout` 10 s | `PG_FAST_FAIL` in `app/common.py`, used by the API and the orchestrator |
| Liveness = "is the process alive" (`/api/live`); readiness still checks the database | `app/api.py`, `k8s/32-api.yaml` |
| Self-healing pool: if the primary fails through the pool for 20 s but a fresh connection works, replace the pool | `heal_pool()` in `app/api.py`; counted in `storycloud_api_pool_resets_total` |

**Local check of the fix** (Compose, `docker pause` on PostgreSQL for 45 s = no answers at all):
liveness stayed 200 (no restart); writes got a clean 503 "retry in a few seconds" instead of
hanging; after the pause, writes worked again at the next probe, and the log showed
`replacing the stuck pool`.

### 5c. The same test after the fix (node3: primary pg-1, Redis, Prometheus)

*(To be filled in after the re-run.)*

## 6. Performance: k6 load test (`tools/load/readers.js`, from this PC)

Each virtual reader: open the story list, open a story, hold its live WebSocket for 10-20 s, repeat.

| | 100 readers | 300 readers |
|---|---|---|
| HTTP requests failed | **0 / 2,283** | **0 / 6,795** |
| HTTP p95 (client side) | 46 ms | 48 ms |
| New reader sees the story (snapshot p95) | 99 ms | 1.08 s |
| WebSocket sessions failed | 1 / 1,141 | 7 / 3,397 |
| Live messages pushed | 25,941 (102/s) | 187,553 (730/s) |
| Thresholds (k6 pass lines) | all pass | snapshot p95 just over 1 s |

At the 300-reader peak (from Grafana): 273 live WebSockets split **89 / 93 / 91** over the three
API copies, server-side p95 21 ms, 37 requests/s, the API using 0.34 CPU cores in total.

**Reading it:** the servers were not the limit. The slow connections took almost exactly 1.05 s,
which is TCP's first retry timer: some connection attempts were dropped once and retried. With
all 300 readers coming from ONE machine (through Docker Desktop and the university network), the
drops are most likely on the client side. The next step would be load from several machines.

## 7. Bugs found and fixed by these tests

| Bug | Fix |
|---|---|
| An API copy stuck read-only after a whole node was lost | section 5b |
| Old persona files on node1 re-created the removed persona controller (crash loop) | moved aside; `deploy.sh` cleans up |
| The "plot writes..." log line appeared twice per round | logged once, after both jobs are queued (`app/orchestrator.py`) |
| `trace_story.py` crashed printing an emoji on Windows | prints UTF-8 |
| The smoke test's Grafana check hit the LOCAL Grafana | pass `--grafana http://<ip>/grafana` |

## Reproduce

```bash
node tools/sync_test.mjs --base http://<public-ip>                       # section 2
python tools/smoke_test.py --base http://<public-ip> --grafana http://<public-ip>/grafana
# on node1 (ssh): failover scenarios, section 5a
python3 failover_test.py postgres --base http://localhost --kubectl "sudo microk8s kubectl"
# k6, section 6
docker run --rm -i -e BASE=http://<public-ip> -e PEAK=100 grafana/k6:0.54.0 run - < tools/load/readers.js
```
