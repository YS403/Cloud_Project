output "public_ip" {
  description = "The cluster's one public address: the app at http://<ip>/"
  value       = azurerm_public_ip.lb.ip_address
}

output "ssh" {
  description = "SSH to each VM: node1 directly on port 22, the others through node1 (ProxyCommand = hop via the jump host, using the same key)"
  value = [for i in range(var.node_count) : i == 0 ?
    "ssh -i ~/.ssh/storycloud_azure_ed25519 ${var.admin_username}@${azurerm_public_ip.lb.ip_address}" :
  "ssh -i ~/.ssh/storycloud_azure_ed25519 -o ProxyCommand=\"ssh -i ~/.ssh/storycloud_azure_ed25519 -W %h:%p ${var.admin_username}@${azurerm_public_ip.lb.ip_address}\" ${var.admin_username}@${local.ips[i]}"]
}

output "private_ips" {
  value = local.ips
}
