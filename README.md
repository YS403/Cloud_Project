# StoryCloud

[![CI](https://github.com/YS403/Cloud_Project/actions/workflows/ci.yml/badge.svg)](https://github.com/YS403/Cloud_Project/actions/workflows/ci.yml)

A private cloud hosting a distributed multi-agent storytelling app (CO3219/CO4219/CO7219 coursework).

**To run it: see [HOW_TO_RUN.md](HOW_TO_RUN.md)** (double-click `start.bat` on Windows, or `./run.sh`).

## Architecture

- **PostgreSQL**: source of truth. Holds stories, passages, the cast's character sheets, chat,
  ideas, votes and users.
- **Redis**: messenger. Streams carry agent jobs and results; Pub/Sub pushes live updates;
  short-lived keys hold orchestrator leases and agent heartbeats.
- **Agents** (stateless containers): Plot, Character and Dialogue write; Critic (double vote) and
  the others judge; Editor polishes the winner; Host reads the readers' chat. All of them share an
  Ollama model server.
- **Stories**: no fixed length. After every passage the story waits for a reader to steer it
  (or "Let the agents decide"); **Finish story** makes the agents write a real ending.
- **Orchestrator**: runs story rounds (propose, critique, commit with a version check). It runs
  several copies, each holding per-story leases.
- **Web app**: home screen and live story page (WebSocket), ideas and upvotes, nickname users.
- **Deployment path**: Docker Compose locally, then MicroK8s locally, then 3 Azure VMs.

## Build steps

| Step | What | Notes | Status |
|---|---|---|---|
| 1 | Data layer: PostgreSQL + Redis in Docker | [docs/steps/01-data-layer.md](docs/steps/01-data-layer.md) | done |
| 2 | Orchestrator + agents, scaling, failover | [docs/steps/02-agents-and-orchestrator.md](docs/steps/02-agents-and-orchestrator.md) | done |
| 3 | API (REST + WebSockets), Next.js UI, nginx gateway | [3a](docs/steps/03a-api.md), [3b](docs/steps/03b-web-ui.md), [3c](docs/steps/03c-gateway.md) | done |
| 4 | Ollama: real models, per-role models, live drafts | [docs/steps/04-ollama.md](docs/steps/04-ollama.md) | done |
| 5 | Agent team: writer choice, weighted voting, editor, guardrails, chat, cast sheets | [docs/steps/05a-agent-team.md](docs/steps/05a-agent-team.md) | done |
| 6 | Kubernetes (MicroK8s): app tier, self-healing, rolling updates, RBAC | [6b](docs/steps/06b-kubernetes-app.md), [6c](docs/steps/06c-kubernetes-demos.md) | done |
| 7 | High availability: CloudNativePG (3 instances, synchronous), read-only fallback, disposable Redis, 2 orchestrators with leases, KEDA autoscaling, PDBs, spread over nodes | [docs/steps/07-high-availability.md](docs/steps/07-high-availability.md) | built; KEDA tested locally |
| 8 | Azure with Terraform: 3 VMs, network, firewall, load balancer, cloud-init installs MicroK8s | [docs/steps/08-azure-terraform.md](docs/steps/08-azure-terraform.md) | done |
| 9 | Monitoring: Prometheus + Grafana (Compose and Kubernetes) | [docs/steps/09-monitoring.md](docs/steps/09-monitoring.md) | done |
| 10 | Load and failover tests (k6, `tools/failover_test.py`) | [docs/steps/10-load-and-failover-tests.md](docs/steps/10-load-and-failover-tests.md) | built, being run |
| 11 | CI: GitHub Actions checks every push (lint, builds, Terraform, k8s YAML, end-to-end smoke test) | [docs/steps/11-ci-cd.md](docs/steps/11-ci-cd.md) | built |
| 12 | Reader steers after every passage, story endings ("Finish story"), agent trace tool | [docs/steps/12-steering-and-endings.md](docs/steps/12-steering-and-endings.md) | done (local + Azure) |
| 13 | Test results on Azure: sync, scaling, monitoring, failover (incl. a whole VM off), load | [docs/steps/13-azure-test-results.md](docs/steps/13-azure-test-results.md) | done |

## Run

See **[HOW_TO_RUN.md](HOW_TO_RUN.md)**. In short:

```bash
./run.sh                  # or start.bat on Windows: builds, downloads the model, starts everything
                          # app at http://localhost:8080, Grafana at http://localhost:3001
./run.sh stop             # stop (data kept)
```
