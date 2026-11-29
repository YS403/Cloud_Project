# Step 11: CI with GitHub Actions (and the plan for CD)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What it is

**CI (continuous integration)**: every push and pull request is checked automatically on a fresh
GitHub machine. Broken code is caught in minutes, not during the demo. Our workflow:
`.github/workflows/ci.yml`. Results: the repo's **Actions** tab, and the badge in the README.

**CD (continuous delivery)**: the same pipeline also ships what passed (build images, push them to
a registry, deploy). Not built yet (see the plan below).

## The two jobs

**1. `checks`** (about 3-5 min). Code and configuration, nothing running:

| Check | Tool | Catches |
|---|---|---|
| Python errors | `ruff --select E9,F63,F7,F82` | syntax errors, undefined names |
| Every module imports | `python -c "import app.x"` | missing functions/packages that would crash a container at start |
| Web build | `npm ci && npm run build` | bad imports, JSX errors |
| Terraform | `fmt -check`, `init -backend=false`, `validate` | invalid infrastructure code (no Google Cloud login needed) |
| Kubernetes YAML | kubeconform | wrong fields or types in manifests (operator types like KEDA's are skipped) |
| Shell scripts | ShellCheck (errors only) | broken bash in run.sh / deploy.sh / migrate.sh |

**2. `e2e`** (about 5-10 min, only if `checks` passed). The WHOLE system, as a user sees it:
1. `.env` from `.env.example`, a random password, `LLM_PROVIDER=mock`.
2. `docker compose up` with `docker-compose.ci.yml`, which swaps Ollama for a tiny stand-in
   (mock agents never call the model, so no 0.8 GB download on every run).
3. `tools/smoke_test.py`: API up + database read-write, web and Grafana answer, a story is
   written to the end, a reader's chat gets an agent's answer, every passage has proposals with votes.
4. On failure: print the logs of the key services. Always: `docker compose down -v`.

Why mock mode here: CI tests OUR system (queues, orchestration, consensus, database, API). The
model's quality and speed are measured separately (`tools/model_bench.py`).

Security choices: `permissions: contents: read` (the workflow can't change the repo), no secrets
used, a fresh random database password each run.

## Checked before the first push (29 Nov, locally)

ruff: pass; all 11 app modules import; `terraform fmt`: pass; ShellCheck: pass; kubeconform: 38
valid, 8 skipped (operator types), 0 invalid. `smoke_test.py` against local MicroK8s with the REAL
model (`--grafana ""`): all checks passed, story finished in 286 s, the host answered the chat,
every winning passage had 2-4 votes. The Compose mock-mode run itself is first tested by GitHub on
the first push.

## The CD plan (when the Google Cloud VMs are next switched on)

1. **Images to GHCR** (GitHub Container Registry, `ghcr.io/ys403/...`): CI builds and pushes them
   with the commit's tag, using the built-in `GITHUB_TOKEN`. Every node pulls the same exact
   version. This replaces copying `.tar.gz` files to each VM by hand, and rollback = an older tag.
2. **Deploy job, manual + approval** (GitHub "environment"), run by a **self-hosted runner on
   node1**: the runner connects OUT to GitHub, so no new port is opened and SSH stays IAP-only.
   It runs `deploy.sh` with the new tag. Manual, because the VMs are deallocated most of the time.
