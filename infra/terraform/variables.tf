variable "project_id" {
  description = "Your Google Cloud project id (gcloud config get-value project)"
  type        = string
}

variable "region" {
  description = "Google Cloud region. europe-west2 = London"
  type        = string
  default     = "europe-west2"
}

variable "zone" {
  description = "Zone for the VMs"
  type        = string
  default     = "europe-west2-a"
}

variable "name_prefix" {
  description = "Start of every resource name (kept different from any older StoryCloud resources in the same project)"
  type        = string
  default     = "storycloud-k8s"
}

variable "node_count" {
  description = "How many VMs (Kubernetes nodes). 3 = a quorum that survives losing one"
  type        = number
  default     = 3
}

variable "machine_type" {
  description = "2 vCPU, 8 GB. 3 of them = 6 vCPUs, inside the free trial's limit"
  type        = string
  default     = "e2-standard-2"
}

variable "disk_gb" {
  description = "Per VM: Ubuntu, MicroK8s, container images and the model (~1.3 GB)"
  type        = number
  default     = 64
}

variable "image" {
  description = "Boot image family: the newest Ubuntu 24.04 LTS at creation time"
  type        = string
  default     = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
}

variable "subnet_cidr" {
  type    = string
  default = "10.0.1.0/24"
}

variable "microk8s_channel" {
  description = "Same version as the local cluster, so the same manifests behave the same"
  type        = string
  default     = "1.35/stable"
}

variable "team_members" {
  description = "Google accounts that may start/stop and SSH into the VMs, e.g. [\"user:someone@gmail.com\"]"
  type        = list(string)
  default     = []
}

variable "team_roles" {
  description = "Roles given to each team member (Editor + IAP-secured Tunnel User = manage the VMs and SSH through IAP)"
  type        = list(string)
  default     = ["roles/editor", "roles/iap.tunnelResourceAccessor"]
}
