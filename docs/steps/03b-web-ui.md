# Step 3b: the Next.js UI (wireframe style)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

Open **http://localhost:3080**. Port 3000 was already taken by another app on this PC, so the UI
publishes 3080 and the container still listens on 3000 inside (`127.0.0.1:3080:3000` means
host:container).

## What was built

| File | Purpose |
|---|---|
| `web/package.json` + `package-lock.json` | Dependencies, pinned exactly (Next.js 15.5, React 19.2) |
| `web/next.config.mjs` | `standalone` output, and the rewrite `/api/*` -> `http://api:8000` |
| `web/app/page.js`, `Home.jsx` | Home: nickname, live story list, new-story form |
| `web/app/story/[id]/page.js`, `Story.jsx` | Story page: live text, viewers, ideas and votes, pause/resume, agent log |
| `web/app/lib.js` | `api()` for REST, `useLive()` for a self-reconnecting WebSocket, `useUser()` |
| `web/Dockerfile` | Multi-stage build |

## Concepts

**Server components vs client components.** `page.js` runs on the **server** for each request.
It reads `PUBLIC_WS_BASE` from the environment and passes it to `Home.jsx` / `Story.jsx`, which
are **client** components (`"use client"`): they run in the browser and hold the live state.

**Runtime config, not build-time config.** Next.js normally bakes `NEXT_PUBLIC_*` variables into
the JavaScript at *build* time, so you'd need one image per environment. Reading the variable in
a server component at request time (`dynamic = "force-dynamic"`) means **one image runs
everywhere** (laptop, Kubernetes, Google Cloud), and only the environment changes. This is the 12-factor
"build once, deploy many" idea.

**Multi-stage Docker build.** There are three `FROM` stages: install deps, build, run. Only the last
stage becomes the image. Compilers, dev files and the full `node_modules` stay behind, so the
image is smaller and has less to attack. `output: "standalone"` makes Next.js copy only the files
the server needs. `npm ci` installs exactly what `package-lock.json` says, so builds are
reproducible.

**Reverse proxy via rewrites (temporary).** The browser calls `/api/stories` on the web server
(same origin, so no CORS), and Next.js forwards it to `http://api:8000`, found by Docker DNS. In
step 3c the gateway takes over this job for both `/api` and `/ws`.

**Snapshot + updates, handled in the browser.** In `Story.jsx`, the first message is a snapshot.
After that, each commit is checked:

| Incoming commit | Meaning | Action |
|---|---|---|
| version <= ours | duplicate (it was in the snapshot too) | ignore |
| version = ours + 1 | the next one | append |
| version > ours + 1 | we missed one (for example a Pub/Sub message lost during a reconnect) | **resync**: fetch the full state again |

This is how a client stays **consistent on top of a fire-and-forget channel**. Versions turn
"maybe missed a message" into "know you missed one and repair it".

**Self-healing connection.** `useLive()` reopens the WebSocket 2 s after any drop. Kill an API
copy and the page shows "reconnecting...", comes back, gets a fresh snapshot, and is correct
again.

**Identity (prototype level).** The nickname is created through `POST /api/users` and remembered
in `localStorage`. There are no passwords. Say this honestly in the report, and name the real fix
(sessions or JWT behind the gateway).

## Later UI changes (agents made visible)

- **One colour and one icon per agent role** (`web/app/agents.jsx`, `ROLES`), the same everywhere:
  navbar chips, the live agent boxes, badges on passages and votes, chat avatars.
  Plot = compass, Character = group of people, Dialogue = speech bubbles, Editor = pen nib,
  Critic = scales, Host = waving hand, Persona = theatre mask. Before, every role had the same
  triangle, so roles could only be told apart by colour (bad for colour-blind users).
- **Hover cards on the navbar chips** (`.tip` in `globals.css`): what the agent does, how many
  copies run, and whether it is busy. Fix: the card inherited the chip's `white-space: nowrap`, so
  long text ran out of the card and was cut off. It now wraps (`max-width: min(300px, 100vw - 32px)`),
  and the last chips open their card to the LEFT so it never runs off the screen.

## Weak point right now (fixed in 3c)

WebSockets go **straight to `ws://localhost:8000`**, which is only api copy 1. HTTP goes through Next.js.
So the browser uses two addresses, and live updates have no load balancing or failover. The
gateway gives one address for everything and spreads WebSockets across all API copies.

## Try it

1. Open http://localhost:3080, pick a nickname, and start a story.
2. Open the same story in a second window (or on your phone on the same Wi-Fi, after 3c).
   Both update together, and "reading now" shows 2.
3. Suggest an idea in one window and vote in the other.
4. `docker kill storycloud-api-1`: the page shows "reconnecting...". Then run
   `docker compose up -d --scale api=2` and it recovers.
