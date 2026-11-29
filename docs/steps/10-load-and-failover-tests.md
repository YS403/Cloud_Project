# Step 10: load and failover tests (measuring, not claiming)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

The rubric rewards evidence. These two tools turn "it is fault tolerant / it scales" into numbers.

## Failover test: `tools/failover_test.py`

A prober does what users do, every 0.5 s, through the public entrance:
reads (`GET /api/stories`), writes (`POST /api/users`, safe to repeat) and `GET /api/health`.
After 10 s it breaks ONE part, keeps probing for 90 s, then reports failed reads/writes, the
longest outage, and the database mode it saw (read-write / read-only).

```bash
# local MicroK8s (Git Bash on Windows); Ubuntu's IP from `hostname -I`
python tools/failover_test.py postgres --base http://172.29.127.176
# on Google Cloud, from node1 (gcloud compute ssh storycloud-k8s-node1 --tunnel-through-iap):
python3 failover_test.py postgres --base http://localhost --kubectl "sudo microk8s kubectl"
```

| Scenario | What it kills | What we expect (and must show) |
|---|---|---|
| `api` | one API pod | no failed reads or writes (2 other copies, PDB) |
| `orchestrator` | one orchestrator | stories keep going; its leases move in <=15 s |
| `postgres` | the database PRIMARY | reads keep working (read-only); writes fail ~10-30 s, then recover |
| `redis` | the Redis pod (comes back empty) | a short blip, then everything rebuilds itself |
| `agent` | every plot-agent pod | rounds wait, then continue when the Deployment replaces them |

Record for each: the numbers it prints + a Grafana screenshot of the same minutes.

### Results: local MicroK8s, 29 Nov (real model, a story running during the tests)

Probes every 0.5 s for 100 s; each scenario broke one part 10 s in.

| Scenario | Failed reads | Failed writes | What else happened |
|---|---|---|---|
| `api` (1 of 3 pods deleted) | 0 / 201 | 0 / 201 | |
| `orchestrator` (1 of 2 deleted) | 0 / 202 | 0 / 202 | the story kept going: v2 -> v4 |
| `agent` (every plot-agent pod deleted) | 0 / 200 | 0 / 200 | replaced; the story then finished (v5) |
| `postgres` (PRIMARY `pg-1` deleted) | 0 / 193 | 0 / 193 | **`pg-2` promoted automatically**; `pg-1` came back as a replica; cluster healthy |
| `redis` (pod deleted, comes back EMPTY) | 0 / 201 | 0 / 201 | health showed "down" for ~3 s, then read-write |

Why the database failover shows 0 failed writes: the promotion took a few seconds, and the
API's connection pool waits up to 3 s for a working connection before giving up, so the
requests were slower (193 probes instead of ~200 in 100 s) instead of failing. The read-only mode
exists for longer failovers (e.g. a whole node down); it was not needed here. Say exactly this in
the report: "0 failed, but delayed", not "no impact".

**Redis wipe with a story in progress** (story 169, 4 passages): Redis was deleted right after
v1, while a reader's question was in flight. The question was answered 17 s later, and the story
went on to finish (v4) 341 s later, with nothing done by hand.

**Bug found and fixed by this test.** During the Redis restart, *opening a story* failed once:
the story snapshot also read the activity log from Redis, so a Redis outage broke a page whose
data is all in PostgreSQL. The same was true for writes: create story, chat, ideas and votes are
saved in PostgreSQL first and THEN announced through Redis, so a Redis error turned a saved
change into an error for the user (and a retried "create story" would make a duplicate).
Fix (`app/api.py`): the log is skipped if Redis is unreachable, and announcements are best
effort (`notify()`); a chat whose job couldn't be queued is re-queued from PostgreSQL by the
orchestrator. Counted in `storycloud_api_redis_skipped_total`.
After the fix, while Redis restarted: open story 0/83 failed, create story 0/21, send chat 0/83.

## Load test: `tools/load/readers.js` (k6)

Simulated readers: open the story list, open a story, hold its WebSocket for 10-20 s (live
updates), repeat. VUs ramp up to `PEAK` (default 100).

```bash
docker run --rm -i --network host -e BASE=http://172.29.127.176 -e PEAK=100 grafana/k6:0.54.0 run - < tools/load/readers.js
```
Pass marks (thresholds): under 1% failed requests, p95 < 500 ms, WebSocket snapshot p95 < 1 s.
Use **mock mode** (`LLM_PROVIDER=mock`) when the question is "does the SYSTEM scale" (queues,
API, WebSockets, database), so CPU-bound model calls don't hide the answer; measure the model
separately (`tools/model_bench.py`).

Things to watch in Grafana while it runs: live readers, API p95, CPU per pod, and whether more
API copies would help (they are stateless: `k scale deploy/api --replicas=4`).

## Already measured (earlier steps)

| Test | Result |
|---|---|
| Rolling update of api/web under load | 4/112 failed before the `preStop` fix, 0/350 after |
| Kill one orchestrator (Azure) | its stories moved in 16 s |
| Ollama spread (Azure) | calls 12 / 15 / 19 over the 3 nodes |
| KEDA (local, step 7) | plot 1->3, critic/character 1->2 under load; back to 1 after ~2 min idle |
| Chat re-queue (Compose) | lost job re-queued after ~140 s, answered once |

## Still to run

- `failover_test.py` for all 5 scenarios on Google Cloud (done locally, see above).
- k6 with PEAK 100 (and higher until something breaks: find the limit and name the bottleneck).
- Pull the plug on one Google Cloud VM during a story (`gcloud compute instances stop storycloud-k8s-node2`).
