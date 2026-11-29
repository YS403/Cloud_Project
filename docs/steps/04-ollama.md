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

## How it fits together

```
plot-agent ──┐                          ┌── ollama copy 1 ─┐
plot-agent ──┼── http://ollama:11434 ───┤                  ├── volume: ollama-models
critic-agent ┘   (DNS spreads calls)    └── ollama copy 2 ─┘   (downloaded once, shared)
```

## How to add (or switch) a model

1. Edit `.env`:
   ```
   OLLAMA_MODELS=llama3.2:1b qwen2.5:1.5b     # every model to download
   PLOT_MODEL=qwen2.5:1.5b                     # the plot agents now use qwen
   CRITIC_MODEL=llama3.2:1b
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
one copy of 1.3 GB in RAM serves many small agents, and agents start in a second. Scale the two
tiers independently: more agents for more parallel *rounds*, more Ollama copies for more
*inference* capacity. In Kubernetes: one Ollama per node (DaemonSet), and agents call their
node's copy (low latency; survives a node loss).

**Shared model store.** All Ollama copies mount the `ollama-models` volume: you download once,
and a new copy starts fast. In Kubernetes: a PersistentVolume, or a per-node hostPath.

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

**Performance numbers.** Each call logs its time, tokens and tokens per second. Measured on this
PC (16 CPU threads, no GPU, llama3.2:1b):

| Call | Typical time | Speed |
|---|---|---|
| Plot proposal (about 100 tokens) | 6-9 s (30 s for the first, while the model loads) | 12-16 tok/s |
| Critic vote (about 50 tokens) | about 5 s | 15-17 tok/s |
| One round (2 proposals + 2 votes) | about 15-25 s | Ollama uses about 6 CPU cores and 2.7 GB RAM |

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
- A 1B model sometimes ignores instructions (it writes too long, or forgets names). The critic
  helps, and the story bible (step 5) helps more.

*Later: the default model is now `gemma3:1b` (0.8 GB) for every role (set in `.env` /
`k8s/01-config.yaml`); the story bible was removed (decision #46) because stories are at most 5
passages; Ollama runs one per node on Kubernetes ([step 8](08-azure-terraform.md)); an NVIDIA GPU
is used automatically on Compose when present (`docker-compose.gpu.yml`).*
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
