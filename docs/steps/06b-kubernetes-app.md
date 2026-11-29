# Step 6b: the whole app on Kubernetes (MicroK8s, one node)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## How to run it

```bash
# Git Bash, project folder. Stop the Compose version first (RAM):
./run.sh stop
bash k8s/load-images.sh                       # build our 2 images, load them into MicroK8s
wsl -d Ubuntu-24.04 --cd /mnt/c/path/to/StoryCloud -- bash k8s/deploy.sh
# keep this window OPEN (see "WSL gotcha"): live pod list + the app's address
wsl -d Ubuntu-24.04 --cd /mnt/c/path/to/StoryCloud -- bash k8s/watch.sh
```
Then open the address it prints (Ubuntu's IP, e.g. `http://172.29.127.176`).

## What runs where

| Kubernetes object | StoryCloud part | Why that kind |
|---|---|---|
| Namespace `storycloud` | Everything | Isolated from other apps (Lab 5's static-site) |
| Secret + ConfigMap | Password, all settings, which model each agent uses | Config outside the image; change a model with no rebuild |
| StatefulSet + PVC | PostgreSQL, Redis | Stable identity + own disk that survives restarts |
| Deployment + PVC + Service | Ollama | One model server; agents reach `http://ollama:11434` |
| Job | `migrate`, `ollama-pull` | Run to completion, retried with back-off |
| 8 Deployments (generated) | plot, character, dialogue, editor, critic, archivist, host, persona ×2 | Stateless: scale each one on its own |
| Deployment (`Recreate`) | Orchestrator | Never two at once until leader election (step 7) |
| Deployment ×2 + Service + probes | API | Rolling updates with zero downtime |
| Deployment + Service | Web (Next.js) | |
| Ingress (Traefik in MicroK8s 1.35) | `/` -> web, `/api` + `/ws` -> api | The single entry point, like our nginx gateway |

**Changed in later steps** (this table is the 6b starting point):
- PostgreSQL -> a CloudNativePG cluster of 3 (`pg-rw` / `pg-r`); Redis -> a Deployment with no disk;
  orchestrator -> 2 copies with per-story leases; API 3 and web 2 copies; agents autoscaled by KEDA
  ([step 7](07-high-availability.md)).
- Ollama -> a DaemonSet, one per node ([step 8](08-gcp-terraform.md)).
- The archivist agent (and the story bible) was removed (decision #46).

## Concepts you saw for real

**Images must be in the cluster.** Kubernetes doesn't use Docker's image store. One node: `docker save`
then `microk8s ctr image import` (`load-images.sh`). Several nodes (Google Cloud): import on every node, or push to a registry ([step 8](08-gcp-terraform.md)).
`imagePullPolicy: Never` = "use the local copy, don't try to download".

**Self-healing.** Killed the Ollama pod: the Deployment made a new one at once; the model came back
from its PersistentVolume (no re-download). The whole WSL machine also restarted several times
(see below): every pod came back by itself, and every story was still there.

**Rolling update.** `kubectl rollout restart deployment` swapped every pod for the new image while
the app stayed up (the API has `maxUnavailable: 0`).

**Liveness for workers.** Agents have no web endpoint; each touches `/tmp/alive`, and an
`exec` probe checks it is fresh. A frozen agent gets restarted.

**The Downward API.** Pods are told their own node and pod name (`NODE_NAME`, `POD_NAME`): the UI
shows which pod served you, and on 3 nodes it shows which VM each agent runs on.

## Two real bugs Kubernetes exposed (good report material)

1. **Retrying temporary failures.** After a restart, the host agent claimed an abandoned chat job,
   but Ollama wasn't ready; the call failed and the job was dropped, so the reader never got an
   answer. Fix: if the model server is unreachable, re-queue the job (up to 3 tries). Tested:
   killed Ollama, sent a chat; the host re-queued it, Ollama came back, and the reader got the reply.
2. **Graceful shutdown (SIGTERM).** Kubernetes stops a pod with SIGTERM, then kills it 30 s later.
   A program running as PID 1 in a container ignores SIGTERM unless it handles it, so during a
   rolling update the *old* host pod kept taking jobs and was killed mid-job. Fix: on SIGTERM, take
   no new jobs, finish the current one, remove the heartbeat, exit. Unstarted jobs stay pending,
   and another agent claims them.

## WSL gotchas (local only, not an issue on the cloud VMs)

- **`localhost` doesn't reach the Ingress**: WSL only forwards ports that a program listens on,
  and the Ingress uses network rules. Use Ubuntu's IP (`hostname -I`).
- **WSL switches Ubuntu off when no terminal is attached**, and MicroK8s goes with it. Keep
  `k8s/watch.sh` open.
- **The laptop going to sleep** freezes and resets the WSL machine, taking the cluster down. During long
  runs keep the PC awake (power settings, or a keep-awake helper).
- **Large images**: `ollama/ollama` is about 8.5 GB unpacked. The first pull takes a while.

## Commands to try

```bash
alias k='microk8s kubectl -n storycloud'        # inside Ubuntu
k get pods -o wide                               # where everything runs
k logs -f deploy/orchestrator                    # rounds, votes, commits
k delete pod -l app=plot-agent                   # self-healing: watch a new one appear
k scale deployment/critic-agent --replicas=3     # horizontal scaling
k rollout restart deployment/api                 # zero-downtime update
k top pods                                       # CPU / memory per pod (metrics-server)
```
