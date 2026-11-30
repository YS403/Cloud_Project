# Step 12: Google Cloud runbook (back up the old setup, build the new cluster, test it)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

Every step below is run **by hand, by us**. No script runs anything by itself: no CI job, no
schedule, no "deploy on push". Do the steps in order; each one says where it runs.

| Where | How to get there |
|---|---|
| **Cloud Shell** | console.cloud.google.com, then the `>_` button. It has `gcloud`, `terraform`, `docker`, `python3` |
| **node 1** | from Cloud Shell: `gcloud compute ssh storycloud-k8s-node1 --zone europe-west2-a --tunnel-through-iap`, then `cd storycloud` |

Get the project into Cloud Shell once: upload a zip of this folder (or `git clone` it once the
`gcp-migration` branch is pushed), then `cd` into it.

## Part A: back up the old setup, then delete it (frees the disks and the vCPU quota)

The old deployment is the K3s cluster on `cp-1`, `w-1`, `w-2` (network `storycloud-net`). Its code is
already safe on the PC (`Documents\My StoryCloud (old Google Cloud project)`, with the original zip).
What only exists in the cloud is its **database** and the drill output in Cloud Shell's `~/evidence`.

1. **Back up** (Cloud Shell): `bash infra/gcp/old-project-backup.sh`
   It starts `cp-1` only, dumps PostgreSQL, adds `~/evidence` and a pod list, packs it all into
   `~/storycloud-old-backup-<date>.tar.gz`, and stops `cp-1` again. It refuses to go on if the dump is empty.
2. **Download it to the PC**: `cloudshell download ~/storycloud-old-backup-<date>.tar.gz`, then put it
   in the old-project folder. Open it once to check it isn't empty.
3. **Delete** (Cloud Shell): `bash infra/gcp/old-project-teardown.sh`
   It lists exactly what it will delete (3 VMs with their disks, 3 firewall rules, the subnet, the
   network) and only goes ahead if you **type the project id**. It never touches the project itself,
   IAM, or anything named `storycloud-k8s-*`. **This cannot be undone**, so only do it after step 2.

## Part B: build the new cluster and deploy

4. **Terraform** (Cloud Shell, in `infra/terraform`). Cloud Shell's `terraform` is only a placeholder
   that prints install instructions; install the real one once per Cloud Shell machine (HashiCorp's
   official apt repository), then call it as `/usr/bin/terraform`, or put `/usr/bin` first:
   ```bash
   wget -qO- https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor --yes -o /usr/share/keyrings/hashicorp-archive-keyring.gpg
   echo "deb [signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/hashicorp.list
   sudo apt-get update && sudo apt-get install -y terraform
   export PATH=/usr/bin:$PATH
   ```
   Then:
   ```bash
   cp terraform.tfvars.example terraform.tfvars   # set project_id; add team_members if you want
   terraform init && terraform validate
   terraform plan -out tfplan                     # READ it: ~15 resources, all named storycloud-k8s-*
   terraform apply tfplan
   ```
5. **Deploy** (Cloud Shell, project folder): `bash infra/gcp/deploy.sh`
   Waits for the 3 nodes, switches on CloudNativePG/KEDA/metrics-server, builds the images and
   imports them on every node, copies the project to node 1 and runs `k8s/deploy.sh` there.
   Only git-tracked files are copied, so commit first.
6. **Smoke test** (Cloud Shell): `python3 tools/smoke_test.py --base http://<public_ip> --grafana ""`
   (`terraform -chdir=infra/terraform output public_ip` prints the address.)

**Grafana** (for every test below): in Cloud Shell
`gcloud compute ssh storycloud-k8s-node1 --zone europe-west2-a --tunnel-through-iap -- -L 3001:localhost:3001`,
then on node 1 `sudo microk8s kubectl -n storycloud port-forward svc/grafana 3001:3000`, then
Cloud Shell's **Web preview, Change port, 3001**.

## Part C: performance and failure tests (together)

Run these as a team, with Grafana open and a screen recorder on. Save every output file and a
screenshot into `docs/evidence/` with the date in the name (e.g. `2026-12-02-throughput.csv`).

**Two modes.** With the real model (`gemma3:1b` on CPU) the model is the bottleneck. To measure the
system itself (queues, database, scaling), switch to the mock model, then back:
```bash
# node 1: mock model
sudo microk8s kubectl -n storycloud patch configmap storycloud-config --type merge -p '{"data":{"LLM_PROVIDER":"mock"}}'
sudo microk8s kubectl -n storycloud rollout restart deployment
# back to the real model: re-run k8s/deploy.sh (it re-applies k8s/01-config.yaml), then the same rollout restart
```

**Stories wait for their readers** (since `0b92c74`, decision #48). A story that someone has open
in a browser stops after every passage until a reader steers or presses "Let the agents decide";
an open-ended story that nobody is reading pauses. The test scripts below create stories with a
fixed number of passages and open no browser, so they run straight through. For a test you watch
live (C4), press "Let the agents decide" after each passage, or keep the browser closed.

| # | Test | Command (where) | What to record | Rubric |
|---|---|---|---|---|
| C1 | **Throughput of the writing path** | `python3 tools/throughput_test.py --base http://<ip> --stories 1 --label "real model, 1 story"`, then `--stories 3`, then `--stories 6` (Cloud Shell) | passages/min, time per passage p50/p95, which nodes wrote | Task 2 evaluation (runtime/throughput) |
| C2 | Same in **mock** mode, before and after adding copies | as C1 with `--label "mock, ..."`; scale with `sudo microk8s kubectl -n storycloud scale deploy/api --replicas=4` (agents are scaled by KEDA) | does throughput grow with copies? where does it stop? | Task 2/3 scalability |
| C3 | **Readers** load test | `docker run --rm -i -e BASE=http://<ip> -e PEAK=100 grafana/k6:0.54.0 run - < tools/load/readers.js` (Cloud Shell) | failed %, p95 latency, snapshot p95 (pass: <1%, <500 ms, <1 s) | Task 2, Task 4 performance |
| C4 | **Dynamic scaling** | `sudo bash tools/record_scaling.sh` (node 1) while a real-model story runs (C1) | copies per role over time + CPU per node; Grafana "agent copies by role" + CPU panels | Task 3 Excellent, Task 4 Excellent |
| C5 | **Consistency under concurrency** | `sudo bash tools/cas_test.sh` (node 1) | PASS lines: N writers -> versions 1..N, no gaps; duplicate refused | Task 3 consistency, conflict resolution |
| C6 | **Pod failover** (5 scenarios) | `python3 tools/failover_test.py api --base http://localhost --kubectl "sudo microk8s kubectl"` and the same for `orchestrator`, `postgres`, `redis`, `agent` (node 1) | failed reads/writes, longest outage, read-only mode seen | Tasks 1-3 fault tolerance |
| C7 | **Whole VM down** | `bash infra/gcp/drill-node-failure.sh` (Cloud Shell); to show a database failover, set `VICTIM=` to the node holding the PostgreSQL primary (printed first) | failed reads, longest outage, database modes, versions never drop, time to full strength | Task 1 "resilience against node failures", Task 4 CAP |

### Results (fill in as we go)

The 29 Nov runs measured the version **before** `0b92c74` (7 agent roles, with persona agents and
persona scenes). Re-run C1 on the current version: without persona scenes a round makes fewer
model calls, so it should be faster.

| Test | Date | Result | Evidence file |
|---|---|---|---|
| Smoke test (old version) | 29 Nov | PASS: 3-passage story in 20 min 10 s, chat answered, every passage voted by other agents | `2026-11-29-gcp-smoke-test.txt` |
| C1 real, 1 / 3 stories (old version) | 29 Nov | 0.54 / 0.39 passages/min, p50 112 s / 301 s, 0 errors | `throughput.csv`, `2026-11-29-C1-real-*.txt` |
| C2 mock, 1 / 3 / 6 / 12 stories (old version) | 29 Nov | 7.2 / 18.5 / 36.1 / 35.5 passages/min; agents 8 -> 16, KEDA cap reached | `throughput.csv`, `2026-11-29-C2-mock-*.txt` |
| Local GPU (RTX 5080, Compose, old version) | 29 Nov | 3 stories: 23.7 passages/min, p50 6.0 s | `2026-11-29-local-gpu-1-3-stories.txt` |
| C1 real, current version | | | |
| C3 k6, 100 readers | | | |
| C4 scaling | | | |
| C5 concurrency | | | |
| C6 failover x5 | | | |
| C7 VM down | | | |

## Part D: stop paying

```bash
gcloud compute instances stop storycloud-k8s-node1 storycloud-k8s-node2 storycloud-k8s-node3 --zone europe-west2-a
```
When the coursework is finished: `terraform destroy` (in `infra/terraform`) deletes everything it made.
