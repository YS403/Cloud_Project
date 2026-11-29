# Step 8: the private cloud on Google Cloud (Terraform + 3 VMs + MicroK8s)

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).
>
> This replaces the earlier Azure build ([08-azure-terraform.md](08-azure-terraform.md), kept for
> history: the numbers measured there were measured on Azure). The Kubernetes part (`k8s/`) is the
> same on both clouds; only `infra/terraform/` changed. **Status: written, not yet applied or
> tested on Google Cloud.**

## How to run it

The easiest place is **Google Cloud Shell** (it already has `gcloud`, `terraform` and your login).
Upload or clone this folder there, then:

```bash
gcloud config set project YOUR_PROJECT_ID
# the free trial limits how many vCPUs RUN at once: stop any other VMs in the project first
gcloud compute instances list
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars    # set project_id (and team_members)
terraform init
terraform plan -out tfplan                      # read what it WILL do first
terraform apply tfplan                          # ~5 min; prints the public IP and SSH commands
```
The state (`terraform.tfstate`) and `terraform.tfvars` are gitignored: they hold the join token,
IDs and IPs. Cloud Shell's home folder is kept between sessions, but copy the state somewhere safe
too, because Terraform needs it to change or delete what it made.

Check the cluster built itself (2-5 minutes after apply):
```bash
gcloud compute ssh storycloud-k8s-node1 --zone europe-west2-a --tunnel-through-iap \
  --command "sudo tail -n 5 /var/log/storycloud-setup.log; sudo microk8s kubectl get nodes -o wide"
```

**Stop paying when you're not using it:**
```bash
gcloud compute instances stop  storycloud-k8s-node1 storycloud-k8s-node2 storycloud-k8s-node3 --zone europe-west2-a
gcloud compute instances start storycloud-k8s-node1 storycloud-k8s-node2 storycloud-k8s-node3 --zone europe-west2-a
```
Stopped = no CPU cost. The disks, the static IP and Cloud NAT still cost a little. The public IP
does NOT change after a restart (it is a reserved static address).

## What Terraform builds

| Resource | Setting | Why |
|---|---|---|
| APIs | Compute Engine, IAP | Needed for VMs and for SSH through IAP |
| VPC `storycloud-k8s-vpc`, subnet 10.0.1.0/24 (europe-west2, London) | custom mode, private Google access | Private network for the 3 VMs; fixed IPs 10.0.1.10-12 so nodes 2-3 know where to join |
| Firewall rules | VMs talk to each other freely; port 80 from anywhere; SSH only from Google's IAP range 35.235.240.0/20 | Least exposure: the cluster's internal ports are never public, and no SSH port is open to the internet |
| Cloud Router + Cloud NAT | outbound only | The VMs have **no public IPs**; NAT lets them download packages, images and the model |
| 3 VMs `e2-standard-2` | 2 vCPU, 8 GB, 64 GB pd-balanced disk, Ubuntu 24.04 | 6 vCPUs in total, inside the free trial's limit |
| Static IP + regional external passthrough network load balancer | port 80 -> any healthy VM's Ingress; TCP health check on port 80 every 5 s | One address for the whole cluster; a dead VM fails the health check and drops out by itself |
| cloud-init (per VM, `user-data` metadata) | installs MicroK8s 1.35; VM 1 makes a join token, VMs 2-3 join | The cluster builds itself at first boot: infrastructure as code, no clicking |
| IAM (optional, `team_members`) | Editor + IAP-secured Tunnel User for each member | Every team member can start/stop the VMs and SSH in with their own Google account |

**Infrastructure as code**: the `.tf` files ARE the documentation. `terraform plan` shows the
difference between the files and what exists; `apply` makes Google Cloud match. Rebuilding
everything is one command, and the files are in git.

**SSH through Identity-Aware Proxy (IAP).** No VM has a public IP and port 22 is closed to the
internet. `gcloud compute ssh ... --tunnel-through-iap` checks your Google login and IAM role,
then tunnels SSH through Google. This replaces Azure's jump host (VM 1 on port 22, the others
through it) and the "SSH only from the admin's IP" rule, so it works from any network and for
every team member. `terraform output ssh` prints the commands. On the VMs, use `sudo microk8s ...`
(your user is created when you first log in, after cloud-init has run).

### Azure -> Google Cloud, part by part

| Azure (before) | Google Cloud (now) |
|---|---|
| Resource group `storycloud-rg` | The project (plus the `storycloud-k8s-` name prefix and labels) |
| VNet 10.0.0.0/16 + subnet 10.0.1.0/24 | VPC (no range of its own) + subnet 10.0.1.0/24 |
| Network security group (NSG) | VPC firewall rules on the network tag `storycloud-k8s-node` |
| Load balancer outbound rule | Cloud Router + Cloud NAT |
| Standard Load Balancer + public IP | Static IP + forwarding rule + regional backend service + health check |
| NAT rule: port 22 to VM 1 (jump host) | IAP TCP forwarding (no SSH port open) |
| `Standard_B2s_v2` in Denmark East | `e2-standard-2` in europe-west2 (London) |
| `custom_data` (cloud-init) | `user-data` metadata (cloud-init) |
| `az vm deallocate` / `az vm start` | `gcloud compute instances stop` / `start` |

## The cluster on top

- 3 MicroK8s nodes, all **voters** in the cluster database (dqlite): lose any one and the other two
  still have a majority, so the control plane keeps working.
- Add-ons: rbac, dns, hostpath-storage, ingress (from cloud-init). For step 7 also run on node 1:
  `sudo microk8s enable metrics-server community` then `sudo microk8s enable cloudnative-pg keda`.
- **Ollama as a DaemonSet**: one model server per VM, each with its own model copy on the node's
  disk. Agents call one Service name (`http://ollama:11434`) and the calls spread over the VMs.
- **Images**: there is no registry yet, so every node imports the images itself. From a PC with
  Docker and the Google Cloud SDK (Git Bash), in the project folder:

```bash
docker compose build orchestrator web
docker save storycloud:dev storycloud-web:dev | gzip > storycloud-images.tar.gz
for n in 1 2 3; do
  gcloud compute scp storycloud-images.tar.gz storycloud-k8s-node$n:~ --zone europe-west2-a --tunnel-through-iap
  gcloud compute ssh storycloud-k8s-node$n --zone europe-west2-a --tunnel-through-iap \
    --command "gunzip -c storycloud-images.tar.gz | sudo microk8s ctr image import --platform linux/amd64 -"
done
```
  A registry (Artifact Registry, or MicroK8s' own) is the cleaner option: every node pulls the same tag.
- **Deploy**: copy the project folder (with your `.env`) to node 1, then run `sudo bash k8s/deploy.sh` there.

## Measured on Google Cloud

Nothing yet. Earlier measurements were taken on Azure; see [08-azure-terraform.md](08-azure-terraform.md).

## Not done yet

The full order of work (backup, deploy with `infra/gcp/deploy.sh`, every test) is in
[step 12](12-gcp-runbook.md).

- `terraform apply` on a real project, then check: 3 nodes Ready, the app at `http://<public_ip>/`,
  the load balancer dropping a stopped VM.
- Step 7's HA build (CloudNativePG, KEDA, in-cluster monitoring) on these VMs.
- `failover_test.py` for all 5 scenarios on Google Cloud, k6 load test, and the "pull the plug"
  test: `gcloud compute instances stop storycloud-k8s-node2` during a story.
