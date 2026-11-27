# StoryCloud on Azure (step 8): infrastructure as code.
#
#   terraform init      download the Azure provider (once)
#   terraform plan      PREVIEW: what would be created, changed or destroyed
#   terraform apply     make Azure match these files
#   terraform destroy   delete everything (apply rebuilds it in ~10 minutes)
#
# What it builds: a resource group; a virtual network with one subnet and a firewall (NSG);
# ONE public IP on a Standard Load Balancer (web in, SSH per VM, the VMs' outbound internet);
# 3 Ubuntu VMs that install MicroK8s and join into ONE cluster by themselves (cloud-init.yaml);
# a nightly auto-shutdown for each VM.
#
# Why the subscription's limits shaped it (Azure for Students, checked 2026-11-27):
#   - only 5 regions are allowed (no UK); only Denmark East offers 2 vCPU / 8 GB VMs to students
#   - 6 vCPUs per region in total: 3 x Standard_B2s_v2 (2 vCPU, 8 GB) uses all of it

terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

provider "azurerm" {
  features {}
  subscription_id                 = var.subscription_id
  resource_provider_registrations = "none" # Compute and Network were registered by hand, once
}

locals {
  name = "storycloud"
  tags = { project = "storycloud", course = "CO3219" }
  # fixed private IPs, so the other VMs know where to join: 10.0.1.10, .11, .12
  ips = [for i in range(var.node_count) : cidrhost(var.subnet_cidr, 10 + i)]
}

resource "azurerm_resource_group" "rg" {
  name     = "${local.name}-rg"
  location = var.location
  tags     = local.tags
}

# The one-time secret the VMs use to join the cluster (MicroK8s "add-node" token).
resource "random_password" "join_token" {
  length  = 32
  special = false
  upper   = false
}
