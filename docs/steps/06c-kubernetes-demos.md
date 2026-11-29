# Step 6c: showing what Kubernetes does for us (local MicroK8s)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

All demos live in one script, run inside Ubuntu (or on a Google Cloud node, with sudo):

```bash
wsl -d Ubuntu-24.04 --cd /mnt/c/path/to/StoryCloud -- bash k8s/demo.sh heal
```

Keep `k8s/watch.sh` open in another window while you run them: you see pods vanish and appear live.

## Demo 1: self-healing (`demo.sh heal [app]`)

**What it does:** deletes the Plot agent's pod (as if its VM process crashed), then times how
long until a replacement is Ready, and checks the agent heartbeats before and after.

**Result (24 Nov 2026, one node):**

| Time | Event |
|---|---|
| 15:05:16.9 | `plot-agent-...-bf4dk` deleted |
| 15:05:20.1 | new pod `plot-agent-...-htl65` Ready: **3.2 s** |
| 15:05:23.3 | 9 of 9 agents sending heartbeats again |

**Why it works:** a Deployment says "I want 1 plot pod". Its controller (the ReplicaSet) keeps
comparing *wanted* vs *actual*. The moment actual = 0, it creates a pod. This loop is called
**reconciliation**, and it is how all of Kubernetes works: you describe the end state, controllers make
it true, forever.

**Why no story work is lost:** the plot agent holds nothing important. Jobs live in a Redis
stream; a job the dead pod had claimed but not finished stays *pending*, and after the idle time
another worker takes it with `XAUTOCLAIM`. Stateless workers + durable queue = a crash costs a
few seconds, not data.

**Gotcha seen:** the very first request through the Ingress after the cluster started hung
for ~2 minutes (Traefik was still warming up). The script now uses `curl --max-time 5`.

## Demo 2: horizontal scaling (`demo.sh scale 3`, then `demo.sh votes`)

**What it does:** `kubectl scale deployment/critic-agent --replicas=3`, then a 3-passage story
("Three Critics", story 34) so the critics have real votes to cast.

**Result (24 Nov 2026):** 2 new critic pods Ready in ~2 s; 11 agents sending heartbeats.
The story finished (3 passages, rounds 6-8). Votes per pod:

| Pod | Votes | Rounds |
|---|---|---|
| `...-6nvmr` (the old one) | 3 | 6, 7, 8 |
| `...-qlhlq` (new) | 1 | 8 |
| `...-sr9nv` (new) | 1 | 6 |

**Why it works:** all critics read the stream `jobs:critic` as one consumer group (`agents`).
Redis hands each job to exactly one member: no vote is done twice or skipped, and nobody had to
tell the new pods about the old one. This only works because the agents are **stateless**.

**Two honest findings (good report material):**

1. **Scaling the agents didn't make the AI faster.** In round 8 two critics voted at the same time,
   but each ran at ~5 tokens/s instead of ~7.5 when alone, because they share **one Ollama on one
   CPU**. More agent pods add parallel *callers*, not *compute*. The real bottleneck is the
   model tier; it scales with more Ollama instances on more nodes (one per VM on the cloud cluster), or GPUs.
   Lesson: find the bottleneck before you scale.
2. **Work isn't split evenly.** Redis gives a job to whichever consumer asks first, not in
   turn (no round robin). The old pod got 3 of 5. Fine for throughput; to balance it you'd
   use one job at a time per agent (we already read `count=1`) and enough load to keep everyone busy.

**Also seen:** Redis keeps a consumer in the group after its pod dies (4 consumers listed for 3
pods: the 4th was the pre-restart critic, idle 40 min, 0 pending). Harmless (`XAUTOCLAIM`
rescues any pending jobs), but untidy: an agent could `XGROUP DELCONSUMER` itself on shutdown.

Scaled back to 1 afterwards to save RAM.

## Side quest: the model on the GPU (Docker Compose)

**Why:** demo 2 showed the model server is the bottleneck. A second Ollama on the *same* CPU
wouldn't help (CPU inference is limited by memory bandwidth; two copies just share it and
double the RAM). This laptop has an idle **NVIDIA RTX 3070 Laptop GPU (8 GB)**.

**How:** `docker-compose.gpu.yml` adds the GPU to the `ollama` service (a Compose *device
reservation*). `run.sh` adds that file automatically when `nvidia-smi` works, by writing
`COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml` to `.env` (so plain `docker compose`
commands use it too). `GPU=0 ./run.sh` forces the CPU. No CUDA install needed in WSL: Docker
Desktop passes the Windows NVIDIA driver through.

**Measured** (`tools/llm_speed.py`: same prompt, 150 tokens, run from our app image):

| | Generation | Prompt reading | One full request |
|---|---|---|---|
| CPU (Ryzen 9 5900HX) | 18-20 tokens/s | ~500 ms | 18-31 s (model reloaded each time) |
| GPU (RTX 3070 Laptop) | 133-160 tokens/s | 6-8 ms | **~1.1 s** |

The very first GPU request took 94 s (one-time warm-up and load); after that the model stays in
video memory (1.7 GB, `ollama ps` says `100% GPU`) and frees ~1.9 GB of system RAM.

**Whole app** (same Compose stack, passages from the database):

| Stories | Time per passage |
|---|---|
| CPU stories 15-21 | 80-195 s |
| GPU story 22 ("Lamp on the GPU", 3 passages) | **15 s** (whole story 45-52 s) |

**Lesson:** scale the *bottleneck*, with the *right hardware*. More agent pods (demo 2) or more
model copies on one CPU barely help; a GPU made the model ~7x faster per token and the app
~5-13x faster per passage.

## Demo 3: rolling update with zero downtime (`demo.sh rollout [deployment] [path]`)

**What it does:** a "reader" asks for `/api/health` every 0.2 s through the Ingress while
`kubectl rollout restart deployment/api` replaces both API pods; then it counts the failures.

**First result: not zero.** 4 of 112 requests failed (2 runs); the failures were **502 Bad Gateway**
from the Ingress, right at the moment an old pod stopped.

**Why (a classic Kubernetes race):** stopping a pod starts two things *in parallel*:

1. the kubelet sends SIGTERM to the container, and uvicorn stops accepting connections;
2. the control plane removes the pod from the Service's endpoints, and Traefik (the Ingress)
   learns about it a moment later.

For that moment Traefik still forwards requests to a pod that has stopped listening: 502.
`maxUnavailable: 0` and readiness probes don't help, because they protect *starting* pods, not
*stopping* ones.

**The fix** (`k8s/32-api.yaml`, `k8s/33-web.yaml`): a `preStop` hook that sleeps 5 s. Kubernetes runs
it *before* SIGTERM, so the old pod keeps serving while the Ingress forgets it, and only then
shuts down. Also `--timeout-graceful-shutdown 10` for uvicorn, so open WebSockets can't hold
a pod for the whole 30 s grace period (browsers reconnect to the new pod by themselves).
MicroK8s 1.35 has a built-in `sleep` action, so the image doesn't need a `sleep` program.

**After the fix:**

| Deployment | Runs | Requests | Failed |
|---|---|---|---|
| api (2 replicas) | 3 | 261 | **0** |
| web (1 replica) | 3 | 89 | **0** |

The cost: each update takes ~5 s longer per pod. That's nothing next to failed requests.

**Gotcha seen:** the update that *applied* the fix gave one 502, because the pod being replaced
was still the old version without the hook. The fix only protects pods that already have it.

## Gotcha: the cluster's own network plugin got stuck

After a `microk8s stop`/`start`, Redis and the archivist hung in `ContainerCreating` and the API
never became Ready. Cause: `calico-node` (the CNI network plugin that gives every pod its IP) was
`0/1`: its process *felix* wasn't answering, so no new pod could join the network. Fix:
`kubectl -n kube-system delete pod -l k8s-app=calico-node`; its DaemonSet created a new one, and
every StoryCloud pod recovered by itself. Self-healing, applied to the cluster's own parts.

## Phase 2 personas, part 1: namespace + RBAC (`k8s/40-personas-rbac.yaml`)

**Goal:** a *persona-controller* will create one Deployment per story character. Before it
exists, decide exactly what it may do, and prove it.

**Least privilege, in four layers:**

| Layer | What | Why |
|---|---|---|
| Own identity | ServiceAccount `persona-controller` | Permissions belong to *this* program, not to every pod |
| Narrow Role | Deployments (+ scale) and read-only pods, **only** in `storycloud-personas` | A Role can't say "only names starting with persona-", so the **namespace is the fence**: the worst a bug can do is delete persona pods |
| No secrets | Persona pods get no API token (`automountServiceAccountToken: false`) and no DB password (they only need Redis + Ollama, by full DNS name `redis.storycloud.svc.cluster.local`) | A compromised persona can't reach the database or the cluster API |
| Hard cap | ResourceQuota: max 8 pods, 2 GiB memory limits in the namespace | Even a buggy controller can't fill the node's RAM |

**Proof:** `bash k8s/check-rbac.sh` asks the API server itself (`kubectl auth can-i --as=...`),
13 checks: 4 things it must be able to do, 9 it must not (delete the core app, read secrets,
touch other namespaces, give itself more power...).

**The big finding:** the first run failed 9 of 13: *everything* was allowed. MicroK8s ships with
**RBAC switched off** (`--authorization-mode=AlwaysAllow`): every pod's account could read the
database password or delete PostgreSQL. `microk8s enable rbac` switched the API server to
`RBAC,Node`; all system pods, Lab 5's static site and StoryCloud kept working, and the checks
went to **13 of 13**. `setup-cluster.sh` now enables `rbac` first, so the cloud VMs never run
without it.

Lesson: **test security, don't assume it.** The YAML was right; the platform default wasn't.

## Phase 2 personas, part 2: one character's own pod, by hand (`k8s/persona.sh`)

**Goal:** before automating it, prove the routing with one hand-made Deployment.
`k8s/persona-template.yaml` is one character's agent (placeholders, so `deploy.sh` skips it);
`bash k8s/persona.sh start 35 3 "Tom"` fills it in and applies it.

**How routing works:** the pod's heartbeat (`agent:*` in Redis, 10 s expiry) carries
`character_id`. For each job about a character, the orchestrator checks for a live, non-stopping
heartbeat with that id: found = the character's own queue `jobs:persona:<id>`; not found = the
shared `jobs:persona` pool, which plays any character from the sheet in the job. The orchestrator
never calls the Kubernetes API.

| Test (story 35, Tom = character 3) | Result |
|---|---|
| Start `persona-3` | rolled out in 3 s; heartbeat with `character_id: "3"`, sole consumer of `jobs:persona:3` |
| Routing | round 18's two votes on passages about Tom went to `jobs:persona:3`; both answered (13 s, 20 s); the `proposals` audit trail shows `persona-3-...` as the voter |
| Failover: `persona.sh stop 3` | heartbeat turned `stopping: true` at once, gone ~10 s later; rounds 20 and 21 got Tom's votes from the shared pool; the story finished (v5), no stall |

**Finding:** jobs the character's pod had received but not started stayed "pending" in a queue
nobody reads any more (here they were leftovers of round 19, which died in a WSL restart; in a
live round they would cost a vote and a full vote timeout). Fixed in part 3.

Note: the orchestrator's log line ("votes [criticx2+characterx1]") lists the role voters only;
persona votes are added on top, so check the audit trail, not the log.

## Phase 2 personas, part 3: the persona-controller (`app/persona_controller.py`, `k8s/42-persona-controller.yaml`)

**A reconciliation loop**, every 10 s: *desired* = the characters of running and paused stories
(PostgreSQL, at most `MAX_PERSONAS` = 6, under the quota of 8); *actual* = the persona Deployments
(Kubernetes API). Then: create the missing, scale a paused story's characters to 0 (and back to 1),
delete the finished ones, and delete a character's queue once no Deployment and no live pod use it.
Comparing state each pass (instead of reacting to events) means a crash or a missed event fixes
itself on the next pass.

It uses the Kubernetes REST API directly (Python standard library + its ServiceAccount token),
so the image needs no Kubernetes client library, and every call is visible in the code.

**Fix from part 2:** on shutdown, a character's own pod moves its unstarted jobs to the shared
pool (`hand_back` in `app/agent.py`) before its heartbeat disappears.

| Test | Result |
|---|---|
| First pass | removed the stale `jobs:persona:3` queue (the round-19 leftovers) |
| New story 68; the character agent adds Nadia (36) | `+ persona-36: Nadia (story 68)` on the next pass; running 4 s later |
| Routing | all 4 persona votes in rounds 24 and 25 came from `persona-36-...` |
| Story finishes (v4) | `- persona-36: story finished`; then `removed the queue jobs:persona:36`; namespace empty |

Not yet tested: pause/resume (scale to 0 and back), the `MAX_PERSONAS` limit, and killing the
controller mid-run.
