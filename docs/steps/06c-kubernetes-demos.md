# Step 6c: showing what Kubernetes does for us (local MicroK8s)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

All demos live in one script, run inside Ubuntu (or later on an Azure node):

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
   model tier; it scales with more Ollama instances on more nodes (one per VM on Azure), or GPUs.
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

After a `microk8s stop`/`start`, Redis and an agent hung in `ContainerCreating` and the API
never became Ready. Cause: `calico-node` (the CNI network plugin that gives every pod its IP) was
`0/1`: its process *felix* wasn't answering, so no new pod could join the network. Fix:
`kubectl -n kube-system delete pod -l k8s-app=calico-node`; its DaemonSet created a new one, and
every StoryCloud pod recovered by itself. Self-healing, applied to the cluster's own parts.

## Cluster security: RBAC, tested (`k8s/check-rbac.sh`)

**Least privilege for every account:**

| Account | Used by | May do |
|---|---|---|
| `storycloud:default` | api, web, orchestrator, agents, Redis | **Nothing** in the Kubernetes API: the app talks to PostgreSQL and Redis, never to the cluster |
| `storycloud:prometheus` | Prometheus | Read-only discovery: list pods and nodes, to find what to scrape |
| Grafana | Grafana | No API token at all (`automountServiceAccountToken: false`): it only talks to Prometheus |

**Proof:** `bash k8s/check-rbac.sh` asks the API server itself (`kubectl auth can-i --as=...`), 13
checks. The app account must NOT read secrets, list or delete pods, create or delete
Deployments, give itself more power, or touch another namespace. Prometheus must be able to list
pods and nodes, and must NOT read secrets, delete or create anything, or bind itself new roles.

**The big finding:** the first run showed *everything* was allowed. MicroK8s ships with **RBAC
switched off** (`--authorization-mode=AlwaysAllow`): every pod's account could read the database
password or delete PostgreSQL. `microk8s enable rbac` switched the API server to `RBAC,Node`; all
system pods and StoryCloud kept working, and every check passed. `setup-cluster.sh` enables
`rbac` first, so the Azure VMs never run without it.

Lesson: **test security, don't assume it.** The YAML was right; the platform default wasn't.
