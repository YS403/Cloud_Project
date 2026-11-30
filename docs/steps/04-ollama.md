# Step 4: real models with Ollama (scalable, any model)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What was built

| File | Change |
|---|---|
| `app/llm.py` | **Providers**: `mock`, `ollama` (streamed), `openai` (any OpenAI-compatible server). It records tokens per second |
| `app/agent.py` | Each agent type has its own model (`LLM_MODEL`). Plot agents publish **live drafts** while writing |
| `docker-compose.yml` | `ollama` service, `ollama-pull` job, `migrate` job, per-role models, longer round timeouts |
| `db/migrations/002_passage_model.sql` + `db/migrate.sh` | Adds `passages.model`. Migrations run as a one-off job on every start |
| `app/api.py` | **One writer and one queue per WebSocket** (a bug fix, explained below) |
| `web/.../Story.jsx` | Drafts shown in grey; the scrolling story box; the model shown per passage |

## The model

Every role uses **`gemma3:1b`** (Google's open Gemma 3, 1 billion parameters, about 1 GB in RAM),
served by Ollama. It's set in `.env` (Compose) and `k8s/01-config.yaml` (Kubernetes). It was
chosen by benchmarking small models on 2 CPU cores for speed and writing quality
(`tools/model_bench.py`).

## How it fits together

```
plot-agent ──┐                          ┌── ollama copy 1 ─┐
plot-agent ──┼── http://ollama:11434 ───┤                  ├── volume: ollama-models
critic-agent ┘   (DNS spreads calls)    └── ollama copy 2 ─┘   (downloaded once, shared)
```

Compose runs one Ollama (it uses an NVIDIA GPU automatically when there is one, through
`docker-compose.gpu.yml`). Kubernetes runs one Ollama per node, as a DaemonSet ([step 8](08-azure-terraform.md)).

## How to add (or switch) a model

1. Edit `.env`:
   ```
   OLLAMA_MODELS=gemma3:1b gemma3:4b     # every model to download
   PLOT_MODEL=gemma3:4b                  # e.g. a bigger model for the plot agents only
   CRITIC_MODEL=gemma3:1b
   ```
2. Run `docker compose up -d`. The `ollama-pull` job downloads anything new, and the agents restart
   with their new model.
3. Each passage records which model wrote it (`passages.model`), so you can compare models
   afterwards. That gives you evaluation data.

To use a different serving stack (vLLM, llama.cpp, a hosted API), set `LLM_PROVIDER=openai`,
`LLM_URL=...` and `LLM_API_KEY=...`, with no code change. Using **2 models at once** needs
`OLLAMA_MAX_LOADED_MODELS=2` and the RAM for both.

## Concepts

**The adapter (provider) pattern.** Agents call one function, `llm.generate()`. Which model
server answers is configuration. This keeps the agents *portable*: the same image runs with
mock, Ollama or a GPU server.

**Model serving as its own tier.** The model lives in a separate service, not inside each agent:
one copy of about 1 GB in RAM serves many small agents, and agents start in a second. Scale the
two tiers independently: more agents for more parallel *rounds*, more Ollama copies for more
*inference* capacity. In Kubernetes: one Ollama per node (DaemonSet), and the calls spread over
the nodes (survives a node loss).

**Model store.** On Compose, Ollama keeps the model in the `ollama-models` volume: you download
once, and a restart is fast. On Kubernetes, each node keeps its own copy on its disk, so an
Ollama pod that restarts doesn't download it again.

**Init / one-off jobs.** `migrate` and `ollama-pull` run, finish and exit. Services that need them
wait with `condition: service_completed_successfully`. Kubernetes has the same idea: a Job, or
an initContainer.

**Schema migrations.** `01-schema.sql` only runs on an *empty* database. Changes after that are
migrations: small, ordered, **idempotent** files (`ADD COLUMN IF NOT EXISTS`), safe to run on
every start. Real projects use Alembic or Flyway to also track which ones have run.

**Streaming.** Ollama sends the answer a few tokens at a time (`"stream": true`). The plot agent
forwards the text-so-far to Redis Pub/Sub at most 3 times a second (**throttling**, which protects
Redis and the browsers).

**CAP, visible on screen.** Drafts are **AP**: instant, never stored, and possibly thrown away. If you
miss one, you lose nothing. Committed passages are **CP**: version-checked in PostgreSQL. Users
see both at once, so the trade-off is visible in the UI, not just in the report.

**Performance numbers.** Each call logs its time, tokens and tokens per second. Measured on 30 Nov
2026 on this PC with `gemma3:1b` on its NVIDIA GPU (the middle half of about 40 calls each, with
two stories running at once):

| Call | Typical time | Speed |
|---|---|---|
| Plot proposal (about 95 tokens) | 3.4-7.2 s | 22-34 tok/s |
| Critic vote (about 60 tokens) | 2.7-3.6 s | 18-29 tok/s |

On a CPU only (as on the Azure VMs) the model is several times slower: the GPU measured about 7x
more tokens per second (decision #35).

## The bug this step exposed (a good report story)

With drafts, many messages per second flow to each browser. The API sent a new viewer's
**snapshot** (large) while the relay task sent **drafts** on the same socket at the same moment.
The frames interleaved, the browser saw a corrupted frame, dropped the connection, reconnected,
and the same thing happened again, so the page stuck at "Connecting...".

The fix is the standard pattern: **a queue per connection, and exactly one writer task**.

- Messages stay in order, and only one coroutine writes to a socket.
- The relay never waits on a slow browser (`put_nowait`).
- A browser more than 500 messages behind is disconnected (**slow-consumer protection**). It
  reconnects and gets a fresh snapshot, so memory can't grow without limit.

The lesson: concurrency bugs often appear only **under load**, which is why we load-test later.

## Weak points to discuss

- CPU inference is the bottleneck by far. GPUs, or more nodes, scale it.
- A 1B model sometimes ignores instructions (it writes too long, or forgets names). The critic's
  votes, the guardrails and the cast's character sheets (step 5) catch most of it.
- Docker's DNS spreads load randomly, not by how busy each Ollama copy is. Kubernetes Services
  are similar. A smarter router would pick the least-busy copy.
- RAM: each Ollama copy holds its own copy of the model in memory. On this PC, keep 1 copy and
  1 model loaded.

## Commands to try

```bash
docker compose logs -f plot-agent critic-agent     # time, tokens and tok/s per call
docker stats storycloud-ollama-1                   # CPU and RAM of the model server
docker compose exec ollama ollama list             # downloaded models
docker compose exec ollama ollama ps               # models loaded in RAM right now
LLM_PROVIDER=mock docker compose up -d plot-agent critic-agent   # back to mock, for load tests
```
