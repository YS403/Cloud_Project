# The 3 VMs. Each one runs cloud-init.yaml on first boot: install MicroK8s, then
# node 1 starts the cluster and nodes 2-3 join it (with the shared one-time token).

resource "azurerm_network_interface" "node" {
  count               = var.node_count
  name                = "${local.name}-node${count.index + 1}-nic"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  tags                = local.tags

  ip_configuration {
    name                          = "internal"
    subnet_id                     = azurerm_subnet.nodes.id
    private_ip_address_allocation = "Static"
    private_ip_address            = local.ips[count.index]
  }
}

resource "azurerm_network_interface_backend_address_pool_association" "node" {
  count                   = var.node_count
  network_interface_id    = azurerm_network_interface.node[count.index].id
  ip_configuration_name   = "internal"
  backend_address_pool_id = azurerm_lb_backend_address_pool.nodes.id
}

resource "azurerm_network_interface_nat_rule_association" "ssh" {
  network_interface_id  = azurerm_network_interface.node[0].id # node1 = jump host
  ip_configuration_name = "internal"
  nat_rule_id           = azurerm_lb_nat_rule.ssh.id
}

resource "azurerm_linux_virtual_machine" "node" {
  count                 = var.node_count
  name                  = "${local.name}-node${count.index + 1}"
  computer_name         = "node${count.index + 1}"
  location              = azurerm_resource_group.rg.location
  resource_group_name   = azurerm_resource_group.rg.name
  size                  = var.vm_size
  admin_username        = var.admin_username
  network_interface_ids = [azurerm_network_interface.node[count.index].id]
  tags                  = local.tags

  disable_password_authentication = true # SSH keys only
  admin_ssh_key {
    username   = var.admin_username
    public_key = file(pathexpand(var.ssh_public_key_path))
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
    disk_size_gb         = var.os_disk_gb
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }

  custom_data = base64encode(templatefile("${path.module}/cloud-init.yaml", {
    first      = count.index == 0
    leader_ip  = local.ips[0]
    token      = random_password.join_token.result
    channel    = var.microk8s_channel
    admin_user = var.admin_username
  }))

  # the image's "latest" changes over time: don't rebuild VMs just because Ubuntu published one
  lifecycle {
    ignore_changes = [source_image_reference, custom_data]
  }
}

# No auto-shutdown schedule: Azure's shutdown feature (Microsoft.DevTestLab/schedules) is not
# offered in denmarkeast. Stop the VMs by hand when not using them (deallocate = no compute cost):
#   az vm deallocate --ids $(az vm list -g storycloud-rg --query "[].id" -o tsv)
#   az vm start      --ids $(az vm list -g storycloud-rg --query "[].id" -o tsv)
