# Step 8 (history): the private cloud on Azure (Terraform + 3 VMs + MicroK8s)

> **Replaced by [08-gcp-terraform.md](08-gcp-terraform.md).** The project moved to Google Cloud
> (decision #47); `infra/terraform/` now builds the Google Cloud version. This page is kept
> because the measurements below were taken on Azure.

> Learning notes written with AI help (Claude). Use them to understand the work. **Do not paste
> them into the report**: the report must be in your own words (module AI policy: amber).

## How to run it

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars   # your subscription id + your own IP for SSH
terraform init
terraform plan -out tfplan                      # read what it WILL do first
terraform apply tfplan                          # ~5 min; prints the public IP and SSH commands
```
Our student login has no MFA token on this PC, so Azure refused writes from local `az`/Terraform.
We ran Terraform in the **portal's Cloud Shell** instead, then downloaded `terraform.tfstate` back
into `infra/terraform/` after each apply (Cloud Shell storage is temporary). The state and
`terraform.tfvars` are gitignored: they hold IDs and IPs.

**Stop paying when you're not using it:**
```bash
az vm deallocate -g storycloud-rg -n storycloud-node1    # same for node2, node3
az vm start      -g storycloud-rg -n storycloud-node1
```
(Auto-shutdown isn't available in this region, so do it by hand.) Deallocated = no CPU cost; the
disks, load balancer and public IP still cost a little.

## What Terraform builds

| Resource | Setting | Why |
|---|---|---|
| Resource group `storycloud-rg` | Denmark East | One place to see, and delete, everything |
| VNet 10.0.0.0/16, subnet 10.0.1.0/24 | no default outbound access | Private network for the 3 VMs; outbound goes through the load balancer |
| Network security group | VMs talk to each other freely; port 80 from anywhere; SSH from YOUR IP only | Least exposure: the cluster's internal ports are never public |
| 3 VMs `Standard_B2s_v2` | 2 vCPU, 8 GB, 64 GB disk, Ubuntu | Student quota is 6 vCPU, so 3 x 2 is the ceiling |
| Azure Load Balancer + 1 public IP | port 80 -> any healthy VM's Ingress; port 22 -> VM 1 only | One address for the whole cluster; a dead VM fails the health probe and drops out by itself |
| cloud-init (per VM) | installs MicroK8s 1.35; VM 1 makes a join token, VMs 2-3 join | The cluster builds itself at first boot: infrastructure as code, no clicking |

**Infrastructure as code**: the `.tf` files ARE the documentation. `terraform plan` shows the
difference between the files and what exists; `apply` makes Azure match. Rebuilding everything is
one command, and the files are in git.

**SSH through a jump host.** The university network blocks high ports, so only VM 1 has SSH (port
22 via the load balancer). VMs 2 and 3 are reached *through* VM 1 (`ProxyCommand`); `terraform
output ssh` prints the commands.

## The cluster on top

- 3 MicroK8s nodes, all **voters** in the cluster database (dqlite): lose any one and the other two
  still have a majority, so the control plane keeps working.
- Add-ons: rbac, dns, hostpath-storage, ingress (+ community, cloudnative-pg, keda for step 7).
- **Ollama as a DaemonSet**: one model server per VM, each with its own model copy on the node's
  disk. Agents call one Service name (`http://ollama:11434`) and the calls spread over the 3 VMs
  (measured 12 / 15 / 19 calls). Losing a VM loses one model server, not the only one.
- **Images**: there is no registry yet. The images were saved to a `.tar.gz`, copied to VM 1 with
  `scp`, passed on to VMs 2 and 3, and imported on each with `microk8s ctr image import`. A registry
  (e.g. Azure Container Registry, or MicroK8s' own) is the cleaner option: every node pulls the
  same tag.

## Measured on Azure

- 3 stories ran at once; agents and Ollama calls spread across the 3 VMs.
- 2 orchestrators shared the stories; when one was frozen, its stories moved in 16 s.
- CPU only (no GPU quota on a student subscription): about 17 s per write job on 2 vCPUs.

## Not done yet

- Step 7's HA changes (CloudNativePG, KEDA, in-cluster monitoring) are tested locally, not yet on
  Azure: the images there are older.
- The "pull the plug" test: deallocate one VM during a story and measure what users notice.
