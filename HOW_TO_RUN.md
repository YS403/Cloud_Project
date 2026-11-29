# How to run StoryCloud

StoryCloud is a live storytelling app. A team of AI agents (Plot, Character, Dialogue, Editor,
Critic, Host, and one persona agent per character) writes a story together, and you
steer it by chatting. Everything runs in Docker containers on your own machine.

## 1. What you need

| | |
|---|---|
| **Docker Desktop** | https://www.docker.com/products/docker-desktop/ (start it and wait until it says *running*) |
| **RAM** | About 6 GB free (the AI model uses about 1.5 GB). Close big browser tabs if your PC is slow |
| **Disk** | About 5 GB (images + the 0.8 GB model) |
| **Internet** | For the first run only (it downloads images and the model) |
| **Git** | To clone the repo: `git clone https://github.com/YS403/Cloud_Project.git` |

No GPU is needed: the model (`gemma3:1b`, via Ollama) runs on the CPU. If your PC has an
NVIDIA GPU, the start script finds it and **asks** whether to use it (much faster; about 1.7 GB of
video memory). Press Enter (or `y`) for the GPU, `n` for the CPU. To decide without the question:
`$env:GPU="1"` or `$env:GPU="0"` before `.\run.ps1` in PowerShell, or `GPU=1 ./run.sh` / `GPU=0 ./run.sh`.
The answer is stored in your own `.env` (never committed), so nothing changes for anyone else.

## 2. Start it

From the project folder:

**Windows:** double-click **`start.bat`**,
or in PowerShell: `.\run.ps1`

**macOS / Linux / Git Bash:** `./run.sh`
(If it says "permission denied": `chmod +x run.sh` first.)

The first start builds the containers and downloads the model, so allow **5-15 minutes**.
Later starts take under a minute. When it's ready, open **http://localhost:8080**.

The script creates a `.env` file the first time (settings plus a random database password).
`.env` stays on your machine and is never committed; don't share it.

## 3. Use it

1. Type a nickname (top right), then start a story on the home page: a title and a premise
   such as *"A boy named Sam and his dad, Mark, dig up a locked box under an oak tree."*
2. Watch the **agent boxes** along the top: each agent shows its own live work (writing,
   judging, polishing...). Hover the names in the yellow bar to see what each agent does.
3. **Chat** with the agents on the right, for example:
   - `Sam is 6ft tall`: a locked fact about a character
   - `Next, the lights go out`: steers what happens in the next passage
   - `Sam has a mum named Nani`: adds a new character with her own persona agent
   - `Who is Mark?`: a question, which the Host answers
4. Under each passage, **"how the agents chose this"** lets you swipe through every proposal,
   with each agent's score and reason.

Stories are at most 5 passages. Each passage takes about 1-2 minutes on a normal CPU
(a few seconds with a GPU). A finished story is read-only: its chat closes.

## 4. Monitoring (Grafana)

While it runs:

| | |
|---|---|
| **Grafana** dashboard | http://localhost:3001 (view without logging in; admin password `admin` unless `GRAFANA_PASSWORD` is set in `.env`) |
| **Prometheus** | http://localhost:9090 |

The StoryCloud dashboard shows live agents, queue backlogs, rounds (committed / conflict / ...),
model speed, API latency and live readers.

## 5. Other commands

| Windows (PowerShell) | macOS / Linux / Git Bash | What it does |
|---|---|---|
| `.\run.ps1 stop` | `./run.sh stop` | Stop everything (stories are kept) |
| `.\run.ps1` | `./run.sh` | Start again |
| `.\run.ps1 mock` | `./run.sh mock` | Start **without** the AI model: instant placeholder text. Good on slow PCs or to test the system itself |
| `.\run.ps1 status` | `./run.sh status` | What is running |
| `.\run.ps1 logs` | `./run.sh logs` | Watch the agents' logs (Ctrl+C to leave) |
| `.\run.ps1 reset` | `./run.sh reset` | Delete ALL data (asks first) |

Plain Docker Compose works too: `docker compose up -d --build`, then `docker compose down`
(add `-v` to delete the data). Run `docker compose up -d --scale plot-agent=3` to try scaling.

## 6. If something goes wrong

| Problem | Fix |
|---|---|
| "Docker is not running" | Open Docker Desktop and wait until it says *running* |
| Page shows **502 Bad Gateway** | A service is still starting; wait 20 seconds and refresh |
| Port 8080 already in use | Another app uses it. In `docker-compose.yml`, under `gateway:`, change `127.0.0.1:8080:80` to e.g. `127.0.0.1:8090:80`, then open http://localhost:8090 |
| Agents are very slow | Normal on a busy CPU. Close other apps, or use `mock` mode |
| Nothing happens in a story | Check it isn't **paused** (button top right of the story page) |
| `run.sh` fails with `$'\r': command not found` | Git converted line endings. Run `git config core.autocrlf false`, delete the folder and clone again |

## 7. Kubernetes and Google Cloud (advanced)

The same app also runs on Kubernetes (MicroK8s), and on 3 Google Cloud VMs built with Terraform
(full steps: [docs/steps/08-gcp-terraform.md](docs/steps/08-gcp-terraform.md)):

| Folder | What | Start with |
|---|---|---|
| `k8s/` | Manifests: replicated PostgreSQL (CloudNativePG), disposable Redis, Ollama on every node, agents autoscaled by KEDA, 2 orchestrators with leases, 3 API + 2 web copies, Ingress, Prometheus + Grafana | `bash k8s/setup-cluster.sh`, then `bash k8s/load-images.sh`, then `bash k8s/deploy.sh` |
| `infra/terraform/` | Google Cloud: VPC, firewall rules, Cloud NAT, load balancer, 3 VMs (no public IPs, SSH through IAP); cloud-init installs MicroK8s and joins the cluster | in Google Cloud Shell: copy `terraform.tfvars.example` to `terraform.tfvars`, set your `project_id`, then `terraform init` and `terraform apply` |
| `tools/` | `failover_test.py` (kill a part, measure the outage), `load/readers.js` (k6 load test), `model_bench.py` | see the comments at the top of each file |

## 8. What's inside

| Folder | Contents |
|---|---|
| `app/` | Python services: agents, orchestrator, API, metrics |
| `web/` | The Next.js user interface |
| `db/` | Database schema and migrations (PostgreSQL) |
| `gateway/` | nginx: the single entry point and load balancer (Compose) |
| `monitoring/` | Prometheus config + Grafana dashboard (generated by `make_dashboard.py`) |
| `k8s/`, `infra/` | Kubernetes and Google Cloud (see section 7) |
| `docs/` | Design notes and decisions |
