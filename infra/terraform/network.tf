# Networking: a private network for the 3 VMs, a firewall, and ONE public entry point.

resource "azurerm_virtual_network" "vnet" {
  name                = "${local.name}-vnet"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  address_space       = [var.vnet_cidr]
  tags                = local.tags
}

resource "azurerm_subnet" "nodes" {
  name                 = "nodes"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [var.subnet_cidr]
  # new subnets have no default internet access any more: outbound goes through the load balancer
  default_outbound_access_enabled = false
}

# The firewall (Network Security Group), on the whole subnet. Azure's built-in rules already allow
# traffic between the VMs (the cluster talks on many ports) and the load balancer's health probes,
# and deny everything else coming in. We open just two doors:
resource "azurerm_network_security_group" "nodes" {
  name                = "${local.name}-nsg"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  tags                = local.tags

  security_rule {
    name                       = "web-from-internet"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = "Internet"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "80"
  }

  security_rule {
    name                       = "ssh-from-admin-only"
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = var.admin_cidr
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "22"
  }
}

resource "azurerm_subnet_network_security_group_association" "nodes" {
  subnet_id                 = azurerm_subnet.nodes.id
  network_security_group_id = azurerm_network_security_group.nodes.id
}

# ---- the load balancer: the cluster's one public address ---------------------------------------
#   port 80            -> port 80 on ANY healthy VM (each runs an Ingress controller)
#   port 22            -> SSH on VM 1 only (the jump host; reach VMs 2..N through it,
#                         because many networks, e.g. the university's, block high ports)
#   outbound           -> the VMs reach the internet (apt, snap, images) through the same IP

resource "azurerm_public_ip" "lb" {
  name                = "${local.name}-ip"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_lb" "lb" {
  name                = "${local.name}-lb"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "Standard"
  tags                = local.tags

  frontend_ip_configuration {
    name                 = "public"
    public_ip_address_id = azurerm_public_ip.lb.id
  }
}

resource "azurerm_lb_backend_address_pool" "nodes" {
  name            = "nodes"
  loadbalancer_id = azurerm_lb.lb.id
}

# A VM only gets web traffic while its Ingress answers on port 80: a dead VM drops out by itself.
resource "azurerm_lb_probe" "http" {
  name                = "ingress-http"
  loadbalancer_id     = azurerm_lb.lb.id
  protocol            = "Tcp"
  port                = 80
  interval_in_seconds = 5
  number_of_probes    = 2
}

resource "azurerm_lb_rule" "http" {
  name                           = "http"
  loadbalancer_id                = azurerm_lb.lb.id
  frontend_ip_configuration_name = "public"
  protocol                       = "Tcp"
  frontend_port                  = 80
  backend_port                   = 80
  backend_address_pool_ids       = [azurerm_lb_backend_address_pool.nodes.id]
  probe_id                       = azurerm_lb_probe.http.id
  disable_outbound_snat          = true # outbound is handled by the rule below
  idle_timeout_in_minutes        = 30   # long-lived WebSockets (the live story page)
}

resource "azurerm_lb_outbound_rule" "internet" {
  name                    = "outbound"
  loadbalancer_id         = azurerm_lb.lb.id
  protocol                = "All"
  backend_address_pool_id = azurerm_lb_backend_address_pool.nodes.id

  frontend_ip_configuration {
    name = "public"
  }
}

resource "azurerm_lb_nat_rule" "ssh" {
  name                           = "ssh-node1"
  resource_group_name            = azurerm_resource_group.rg.name
  loadbalancer_id                = azurerm_lb.lb.id
  frontend_ip_configuration_name = "public"
  protocol                       = "Tcp"
  frontend_port                  = 22
  backend_port                   = 22
}

# The SSH rule used to be one per VM (ssh[0..2] on ports 50001-50003). "moved" tells Terraform the
# old ssh[0] IS the new single rule, so it updates it in place instead of delete + recreate.
moved {
  from = azurerm_lb_nat_rule.ssh[0]
  to   = azurerm_lb_nat_rule.ssh
}

moved {
  from = azurerm_network_interface_nat_rule_association.ssh[0]
  to   = azurerm_network_interface_nat_rule_association.ssh
}
