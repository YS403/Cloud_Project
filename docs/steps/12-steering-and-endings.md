# Step 12: reader steering after every passage, and real story endings

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## How it works

| Area | How | Decision |
|---|---|---|
| Story length | **No fixed length**: a story runs until a reader presses **Finish story** (`max_passages` is only an optional cap, used by the tests) | #41 |
| Steering | After **every** passage the story **waits**: the Host asks "What should happen next?" and the next round starts only when a reader answers or presses **Let the agents decide** | #41 |
| Characters | The cast's character sheets (with readers' locked facts) are seen by every agent | #40 |
| Ending | **Finish story** runs one more round that writes an **ending** resolving the story; then **THE END** | #42 |

## The story's life cycle (the `stories.status` column)

```
running ──(passage done, a reader is watching)──► running + WAITING (Redis key story:N:awaiting)
   ▲                                                   │ reader steers / "Let the agents decide"
   └───────────────────────────────────────────────────┘
running ──(passage done, nobody watching)──► paused          (no writing to an empty room)
running / paused ──("Finish story")──► ending ──(ending passage committed)──► finished
```

- `ending` is a new status (migration `009_story_ending.sql` widens the CHECK constraint).
- Waiting is **not** a status: it is a Redis key, because it is short-lived and only the
  scheduler needs it (`waiting()` skips the story; nothing runs, so waiting costs no CPU).
- Pressing Finish before any passage exists just sets `finished` (nothing to end).
- A finished story is read-only: the chat closes and it can't be resumed (the API answers 409).

## How the ending is written (and why it takes two steps)

The ending reuses the normal round (proposals, guardrail, weighted votes, editor, compare-and-set
commit). What changes when the context says `final`:

1. **Plot writes** (resolving the story is plot's job), and ordinary reader suggestions are left
   out. A reader's steer is still honoured.
2. Each proposal is **two model calls**:
   - *plan*: "In ONE sentence, how is the main mystery or conflict solved: who, and why?"
   - *write*: the last passage from **only** the premise, the cast, the previous passage and
     that solution sentence.

   The orchestrator allows twice the usual time for these proposals.
3. **Guardrail:** an ending that finishes on a question is dropped.
4. **Voters judge it as an ending:** 3.0 or lower if the mystery stays unanswered, something
   new is added, or it ends on a cliffhanger.
5. The commit sets `finished`, the Host posts "The End…", and the page shows **THE END**.

**Measured with gemma3:1b on the same real stories:**

| Approach | Endings that explained who/why |
|---|---|
| "End the story" appended to the normal prompt | 0 of 4: the normal system prompt says "add a new event, discovery or complication", and the model obeyed that instead |
| JSON schema with "what really happened" fields (constrained decoding) | worse: text cut off mid-word, new clues added |
| Two steps: plan the solution, then write it with little context | about 3 of 4 |

Why less context helps: with the whole story in front of it, a small model just *continues* the
mystery. The editor had the same problem earlier (step 5a), and the same fix worked.

**Honest limit:** some endings still drift (one browser test ended on "…he was now its next
target"). A bigger model would fix most of this. The mechanism (status, round, votes, guardrail)
doesn't depend on the model.

## A UI race: polled state vs pushed state

Each agent's box on the story page gets two kinds of information:
- **pushed** live events over the WebSocket (start / draft / done);
- **polled** heartbeats from `GET /api/agents` every 3 s. These let a page that was opened
  mid-job still show the agent as busy.

**The bug:** a poll taken while the editor was polishing could arrive *after* the editor's
"done" event. The older "busy" then overrode the newer "done", so the box showed "polishing…
thinking" for up to 3 s, exactly when a new passage appeared.

**The fix:** each poll records when it was taken (`seen`). A box ignores a heartbeat that is
older than its own last live event (`agents.jsx`). This is a small example of choosing between
two eventually consistent sources: the newer one wins.

**Test:** a browser test sampled the Editor's box every 100 ms for 3.5 s after each of 3
passages, and it never showed busy.

## Files

| File | Change |
|---|---|
| `db/migrations/009_story_ending.sql` | `ending` status |
| `app/store.py` | `context()` adds `final`; `commit(..., final)` sets `finished` and returns (version, status); `running_stories` includes `ending` |
| `app/orchestrator.py` | the ending round (plot writes; longer proposal time; "no question at the end" guardrail); "The End" message; waiting stops when a story is ending |
| `app/agent.py` | `write_ending()` (plan, then write); voters' ending criterion |
| `app/api.py` | `POST /api/stories/{id}/status` accepts `ending`; a finished story can't be resumed |
| `web/app/story/[id]/Story.jsx` | "Write the ending" confirm; "writing the ending" pill; THE END |
| `web/app/agents.jsx` | the stale-heartbeat fix |
| `web/app/globals.css` | ending styles; the landing-page icon fix (a `.team-tile span` rule was un-centring the role icons) |
| `tools/trace_story.py` | `--finish` mode and an ending check; prints the ending in full |

## Results (30 Nov 2026, local Compose, gemma3:1b on CPU)

| Test | Result |
|---|---|
| `trace_story.py --passages 4` (fixed length) | finished at v4; all 6 agents PASS; ending PASS |
| `trace_story.py --passages 4 --finish` (Finish pressed at v3) | finished at v4; ending PASS; 5 of 6 agents (dialogue had no turn in a 4-passage story with a steer and an ending) |
| Browser: steer, Finish story, Write the ending | confirm shown, pill "writing the ending", the waiting banner goes away, ending passage written, THE END shown, chat closed, no page errors |
| Edge cases (API) | Finish with 0 passages: `finished` at once; resume a finished story: 409 |
| `smoke_test.py` | all checks passed |

## Weak points to discuss

- Ending quality depends on the model. With 1B parameters it's better but not reliable. A
  bigger model, or a critic on a bigger model, is the obvious upgrade.
- "Ends on a question" is the only rule-based check on an ending. It can't tell whether the
  mystery was actually answered; only the votes judge that.
- Each ending proposal is two model calls, so the last round is slower.

## Try it

```bash
python tools/trace_story.py --passages 4            # fixed length: the last passage is the ending
python tools/trace_story.py --passages 4 --finish   # no length: presses "Finish story" before the last
docker compose logs -f orchestrator | grep -iE "ending|THE END|waiting|carrying on"
```

In the browser: start a story, steer it after a passage, then press **Finish story**, then
**Write the ending**.
