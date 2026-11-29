# StoryCloud on Google Cloud (step 8): infrastructure as code.
#
#   terraform init      download the Google provider (once)
#   terraform plan      PREVIEW: what would be created, changed or destroyed
#   terraform apply     make Google Cloud match these files
#   terraform destroy   delete everything (apply rebuilds it in ~10 minutes)
#
# What it builds, inside ONE existing project: a VPC with one subnet and firewall rules; Cloud NAT
# so the VMs (which have NO public IPs) can reach the internet for apt, snap and images; ONE static
# public IP on a regional network load balancer (web in); 3 Ubuntu VMs that install MicroK8s and
# join into ONE cluster by themselves (cloud-init.yaml). SSH goes through Identity-Aware Proxy
# (IAP), so no SSH port is open to the internet.
#
# Why the free trial's limits shaped it: the trial caps how many vCPUs can RUN at once (8 per the
# archived terms), so 3 x e2-standard-2 (2 vCPU, 8 GB) = 6 vCPUs fits. Stop any other running VMs
# in the project first (stopped VMs don't count against the cap).

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  zone    = var.zone
}

locals {
  name   = var.name_prefix
  labels = { project = "storycloud", course = "co3219" }
  tag    = "${var.name_prefix}-node" # network tag: the firewall rules apply to VMs carrying it
  # fixed private IPs, so the other VMs know where to join: 10.0.1.10, .11, .12
  ips = [for i in range(var.node_count) : cidrhost(var.subnet_cidr, 10 + i)]
}

# The APIs this needs (already on in most projects; turning them on again is harmless).
resource "google_project_service" "compute" {
  service            = "compute.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "iap" {
  service            = "iap.googleapis.com" # SSH through Identity-Aware Proxy
  disable_on_destroy = false
}

# The one-time secret the VMs use to join the cluster (MicroK8s "add-node" token).
resource "random_password" "join_token" {
  length  = 32
  special = false
  upper   = false
}

# Team access: every member can start/stop the VMs and SSH in through IAP with their OWN Google
# account (no shared SSH key, no admin IP to keep up to date). Additive: it never removes anyone.
resource "google_project_iam_member" "team" {
  for_each = { for pair in setproduct(var.team_members, var.team_roles) : "${pair[0]} ${pair[1]}" => pair }
  project  = var.project_id
  member   = each.value[0]
  role     = each.value[1]
}
