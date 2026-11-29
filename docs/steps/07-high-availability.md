# Step 7: high availability and autoscaling (local MicroK8s)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## How to run it

```bash
# Git Bash, project folder. Stop the Compose version first (RAM):
./run.sh stop
# one time: the two operators this step needs
wsl -d Ubuntu-24.04 -u root -- microk8s enable community
wsl -d Ubuntu-24.04 -u root -- microk8s enable cloudnative-pg keda
bash k8s/load-images.sh
wsl -d Ubuntu-24.04 --cd /mnt/c/path/to/StoryCloud -- bash k8s/deploy.sh
```
The first time, `deploy.sh` also MOVES the data: it copies every story from the old single
PostgreSQL into the new cluster, scales the old one to 0 and keeps its disk as a backup.

## What changed since 6b

| Part | Before (6b) | Now | Why |
|---|---|---|---|
| PostgreSQL | 1 pod (StatefulSet) | CloudNativePG cluster `pg`: 1 primary + 2 replicas, synchronous (ANY 1) | A dead primary is replaced automatically; a commit is on 2 copies before it counts |
| Database address | `postgres` | `pg-rw` (primary, writes), `pg-r` (any copy, reads) | The Services follow the primary after a failover |
| Redis | StatefulSet + disk | Deployment, no disk (`--save "" --appendonly no`) | Redis is only the messenger: an empty Redis rebuilds itself from PostgreSQL |
| Orchestrator | 1 copy (`Recreate`) | 2 copies, per-story leases | Stories are shared out; a dead one's stories move in <=15 s |
| API / web | 2 / 1 copies | 3 / 2 copies + PodDisruptionBudgets | A node can be drained without taking the app down |
| Agents | fixed `replicas:` | KEDA ScaledObjects (no `replicas:` in the YAML) | Copies follow the work |
| Placement | anywhere | `topologySpreadConstraints` on hostname, tolerations 30 s | Copies spread over nodes; pods leave a dead node in ~30 s, not 5 min |

## The database: CloudNativePG

An **operator** is a controller that knows how to run one piece of software. You write *what*
you want (`kind: Cluster`, `instances: 3`), and it does the *how*: init the primary, clone the
replicas, set up streaming replication, watch them, and promote a replica if the primary dies.

- `minSyncReplicas: 1 / maxSyncReplicas: 1`: every commit waits for ONE replica to confirm it.
  If the primary dies, the newest replica has every committed passage (no lost story text).
- Kubernetes itself is the referee. The operator promotes only through the API server, which
  needs a quorum of the 3 nodes, so a cut-off minority can't elect a second primary (no split-brain).
- `failoverDelay: 0`: promote at once.

**Read-only fallback (the API).** Reads try the primary first, then any copy (`pg-r`). While a
failover runs, readers still see their stories; writes get **HTTP 503 "the database is failing
over"** with `Retry-After: 5`. `/api/health` says `"database": "read-write"` or `"read-only"`.
Connection pools check each connection before use (`check_connection`), so after a failover they
reconnect to the new primary instead of handing out dead connections.

CAP in one line: committed story text is **CP** (one primary; a minority stops writing), story
reads stay **available** read-only during a failover, and drafts/heartbeats are **AP**.

## Disposable Redis: what makes it safe

If Redis restarts empty, everything in it is rebuilt or redone:
- **Leases**: orchestrators take the stories again (fair share).
- **Rounds in progress**: lost; the next round starts from the version in PostgreSQL.
- **Readers' chat messages**: saved in PostgreSQL *first*. Every 30 s one orchestrator (Redis lock
  `lock:requeue_chats`) looks for messages with no answer after 120 s and queues them again.
- **No double answers**: `claim_chat` is a FENCE: `UPDATE chat_messages SET intent = ... WHERE id = ...
  AND intent IS NULL`. Only the first handler flips it, so a re-queued message is answered once.
  Tested: re-queued after ~140 s, answered once, no duplicate.

## Autoscaling the agents: KEDA

KEDA (Kubernetes Event-Driven Autoscaling) feeds a number to a normal HorizontalPodAutoscaler.
Our number is **the work for that role**, from Prometheus:

```
(max(storycloud_queue_waiting{queue="jobs:plot"}) + max(storycloud_queue_in_progress{queue="jobs:plot"})) or vector(0)
```
`threshold: 1` = one job per copy. Two plot proposals waiting -> 2 plot agents, which then write
them **at the same time**.

| Choice | Value | Why |
|---|---|---|
| min copies | 1 (persona 2) | The orchestrator only gives work to roles with a live heartbeat, so 0 would never wake up |
| max copies | 3 (editor, host 2; persona 4) | The model server is the real limit; more agents than it can serve just queue |
| scale up | at once | Help while the round is still running |
| scale down | after 120 s idle | Rounds have short gaps; don't flap between them |
| fallback | min copies | If Prometheus is down, keep a safe fixed count instead of guessing |

Why not KEDA's built-in Redis Streams scaler: it counts waiting jobs OR jobs in progress, not the
sum, so a busy agent with one job queued behind it would never get help.

**Measured (29 Nov, local, gemma3:1b, story 134, 3 passages):**

| Time | Copies | Work queued |
|---|---|---|
| 23:58 | plot 3, critic 2, character 2 (from 1) | plot 2, critic 2, character 2 |
| 00:01 | plot 2 | plot 2 |
| 00:03 | all back to 1 ("All metrics below target") | none |
| 00:06 | story finished (v3) | none |

Show it live: `k get hpa -w`, and Grafana's "agent copies by role" panel.
Personas are different on purpose: the persona-controller gives each character **one** pod; KEDA
scales only the shared persona pool.

## Bugs and gotchas found while doing this

1. **`deploy.sh` never applied `k8s/50-monitoring.yaml`**: its loop only took files `2*`-`4*`.
   With no Prometheus, KEDA had no numbers (it would have sat at its fallback). Fixed: `5*` added.
2. **A file reverted on disk.** `app/store.py` had been overwritten with an older copy (probably an
   editor tab saving an old version), so every round failed with `AttributeError`. `git status`
   showed it at once; restored from git. Lesson: check `git status` when "impossible" errors appear.
3. **Pods "Running" that weren't.** After WSL had been stopped, `kubectl` showed old pods as
   Running, the kubelet logged "container runtime status check may not have completed yet", and
   the operator's webhook timed out. `microk8s stop` then `microk8s start` fixed it (restarting
   only kubelite or containerd did not).
4. **WSL shuts Ubuntu down when nothing is attached.** Keep `wsl -d Ubuntu-24.04 -e sleep infinity`
   (or `k8s/watch.sh`) running while you use the cluster.

## Commands to try

```bash
alias k='microk8s kubectl -n storycloud'
k get cluster pg                       # INSTANCES 3, READY 3, "Cluster in healthy state", PRIMARY pg-1
k get pods -l cnpg.io/cluster=pg -L role
k get scaledobject                     # READY True; ACTIVE True while a role has work
k get hpa -w                           # watch copies change during a story
k get pdb                              # how many copies may be down at once
k delete pod pg-1                      # failover: a replica becomes primary (see step 10)
```

## Tested

All 5 failover scenarios and a Redis wipe mid-story passed on this cluster: 0 failed user
requests, automatic database promotion (`pg-1` -> `pg-2`). Details and one bug the Redis test
found: [step 10](10-load-and-failover-tests.md).

## Still to do

- The same on the 3 Google Cloud VMs (step 8), plus switching one VM off.
