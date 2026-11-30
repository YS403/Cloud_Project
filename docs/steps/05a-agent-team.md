# Step 5a: the agent team, consensus and guardrails

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## What was built

| File | Change |
|---|---|
| `app/agent.py` | 5 roles in one program: plot, character and dialogue **write**; editor **edits**; **every** role can **vote**, judging from its own speciality |
| `app/orchestrator.py` | Chooses the writer, validates proposals (guardrail), runs weighted multi-agent votes, the editor stage, idea use, and adapts to which agent types are alive |
| `app/store.py` | Top reader idea; the commit also marks the idea used, **in the same transaction** |
| `db/migrations/003_passage_edited_by.sql` | Records which editor polished a passage |
| `docker-compose.yml` | `character-agent`, `dialogue-agent`, `editor-agent`; `VOTES_PER_PROPOSAL`, `CRITIC_WEIGHT` |
| UI | Role per passage, "polished by", editor drafts, used ideas |

## One round now

```
choose writer ──► 2 proposals ──► GUARDRAIL ──► votes (critic x2 + other type x1) ──► editor ──► commit
 (rules + who       (plot gets        (drop repeats,    (weighted average;               (edit kept only if
  is alive)          the top idea)     empty dialogue)   best wins)                       still the same text)
```

After each commit the story waits for a reader to steer it, and "Finish story" runs one last
round that writes the ending ([step 12](12-steering-and-endings.md)).

## Concepts

**Specialised agents, one image.** Every role runs the same image; `AGENT_ROLE` picks the system
prompt and which jobs it takes. Each role has its own queue (`jobs:plot`, `jobs:dialogue`, ...),
so each can be scaled separately, for example 3 dialogue agents if dialogue is the bottleneck.

**Agentic orchestration (choosing who acts).** `choose_writer()` uses readable rules: the opening
goes to plot; if no one has spoken lately, dialogue; every 4th passage, character; otherwise plot.
It also checks **heartbeats**, so a dead agent type is never chosen and the work goes to another
type. Rules are predictable and explainable; an LLM "director" choosing would be more flexible
but slower and less reliable (a trade-off to discuss).

**Consensus by weighted voting.** Each proposal is judged by `VOTES_PER_PROPOSAL` voters of
*different* types (never the author's own type, so there is no self-voting bias). The critic
counts double. The score is `sum(score x weight) / sum(weight)`. Different specialities judge
different qualities (plot: momentum; character: consistency; dialogue: voice), which is a simple
"wisdom of crowds" effect that reduces one model's odd judgement. Every agent now **proposes,
evaluates others and adapts** (it skips stale jobs), as the brief asks.

**Pipeline stage with graceful degradation.** The editor polishes the winner. If there is no
editor, it times out, or its version fails the guardrail, the original is committed. An optional
stage must never block the core path.

**Guardrails: rules before and after the model.** Small models make predictable mistakes, and
cheap rules catch them:

| Rule | Where | Catches |
|---|---|---|
| Cut back to the last full sentence | agent | Replies stopped by the token limit |
| Drop near-copies of recent passages (similarity over 0.75) | orchestrator, before the votes | The model repeating itself |
| Dialogue must contain quotation marks | orchestrator | A dialogue agent ignoring its job |
| An edit must stay similar (at least 0.5) and close in length (0.6-1.4x) | agent and orchestrator | The editor rewriting or replacing the passage |
| The editor sees only the passage, not the story | agent | It "polishing" a passage into an older one |

Running the rules **before** voting also saves compute: no model votes are wasted on bad text.
This is the same idea as the safety gate in Lab 5's LLM agent.

**Ideas, atomically.** The top-voted open idea goes into plot rounds. The commit transaction
also sets the idea to `used`, so an idea can never be marked used for a passage that didn't
commit (atomicity, the A in ACID).

## Cost: why rounds are slower now

One passage needs 2 writes + (2 proposals x 2 voters) + 1 edit = **7 model calls**, against 4
before. On this CPU that is about 60-90 s per passage. The knobs:

| Setting | Effect |
|---|---|
| `PROPOSALS_PER_ROUND` | More choice, more calls |
| `VOTES_PER_PROPOSAL` | Stronger consensus, more calls |
| Drop the editor (`docker compose stop editor-agent`) | 1 call fewer; the system adapts |
| `--scale ollama=N` (on more machines) | More inference capacity, so faster rounds |

This quality-versus-cost trade-off drives the scaling work in step 7: more voters mean more
jobs, and more jobs should mean more agent copies.

## Weak points to discuss

- Similarity checks are crude (character overlap, not meaning). Embeddings would be better, at
  the cost of another model.
- Small models still make continuity slips. Agents see the premise, the cast's character sheets
  (with readers' locked facts) and the last 6 passages; a very long story's early events can be
  forgotten.
- The writer rules are fixed. A learning or LLM-based director could adapt to the genre.

## Try it

```bash
docker compose logs -f orchestrator          # who writes, why, votes, guardrail drops
docker compose stop dialogue-agent           # watch: "dialogue agents are down, so plot writes instead"
docker compose start dialogue-agent
docker compose up -d --scale critic-agent=2  # two critics share the voting jobs
```
