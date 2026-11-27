variable "subscription_id" {
  description = "The Azure for Students subscription id (az account show --query id -o tsv)"
  type        = string
}

variable "location" {
  description = "Azure region. Students may use only 5 regions; Denmark East is the one offering B2s_v2"
  type        = string
  default     = "denmarkeast"
}

variable "node_count" {
  description = "How many VMs (Kubernetes nodes). 3 = a quorum that survives losing one"
  type        = number
  default     = 3
}

variable "vm_size" {
  description = "2 vCPU, 8 GB, burstable. 3 of them = the subscription's 6 vCPU limit"
  type        = string
  default     = "Standard_B2s_v2"
}

variable "os_disk_gb" {
  description = "Per VM: Ubuntu, MicroK8s, container images and the model (~1.3 GB)"
  type        = number
  default     = 64
}

variable "admin_username" {
  type    = string
  default = "azureuser"
}

variable "ssh_public_key_path" {
  description = "Public half of the key made for these VMs (the private half never leaves this PC)"
  type        = string
  default     = "~/.ssh/storycloud_azure_ed25519.pub"
}

variable "admin_cidr" {
  description = "The only address allowed to SSH in: your public IP with /32 (curl https://api.ipify.org)"
  type        = string
}

variable "vnet_cidr" {
  type    = string
  default = "10.0.0.0/16"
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
