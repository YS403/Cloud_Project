# Networking: a private network for the 3 VMs, firewall rules, outbound NAT, and ONE public entry point.

resource "google_compute_network" "vpc" {
  name                    = "${local.name}-vpc"
  auto_create_subnetworks = false # we make our own subnet with a fixed range
  depends_on              = [google_project_service.compute]
}

resource "google_compute_subnetwork" "nodes" {
  name                     = "${local.name}-nodes"
  network                  = google_compute_network.vpc.id
  region                   = var.region
  ip_cidr_range            = var.subnet_cidr
  private_ip_google_access = true # reach Google APIs without a public IP
}

# ---- firewall: Google Cloud blocks all incoming traffic by default; we open just three doors ----

# 1. The VMs talk to each other freely (Kubernetes, MicroK8s' dqlite, the pod network, PostgreSQL
#    replication, Redis ...), but only from inside the subnet.
resource "google_compute_firewall" "internal" {
  name          = "${local.name}-allow-internal"
  network       = google_compute_network.vpc.name
  source_ranges = [var.subnet_cidr]
  target_tags   = [local.tag]
  allow {
    protocol = "all"
  }
}

# 2. Web on port 80 from anywhere. The load balancer is "passthrough" (it does not proxy), so
#    packets reach the VMs with the visitor's own address; its health checks come from Google's
#    ranges (35.191.0.0/16, 209.85.152.0/22, 209.85.204.0/22), which 0.0.0.0/0 already covers.
resource "google_compute_firewall" "web" {
  name          = "${local.name}-allow-web"
  network       = google_compute_network.vpc.name
  source_ranges = ["0.0.0.0/0"]
  target_tags   = [local.tag]
  allow {
    protocol = "tcp"
    ports    = ["80"]
  }
}

# 3. SSH ONLY from Google's Identity-Aware Proxy range. Port 22 can't be reached from the internet;
#    `gcloud compute ssh --tunnel-through-iap` checks your Google login and IAM role first.
resource "google_compute_firewall" "ssh_iap" {
  name          = "${local.name}-allow-iap-ssh"
  network       = google_compute_network.vpc.name
  source_ranges = ["35.235.240.0/20"]
  target_tags   = [local.tag]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

# ---- outbound: the VMs have no public IPs, so Cloud NAT gives them internet access --------------
# (apt, snap, container images, the Ollama model). Nothing can connect IN through NAT.

resource "google_compute_router" "router" {
  name    = "${local.name}-router"
  region  = var.region
  network = google_compute_network.vpc.id
}

resource "google_compute_router_nat" "nat" {
  name                               = "${local.name}-nat"
  router                             = google_compute_router.router.name
  region                             = var.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}

# ---- the load balancer: the cluster's one public address ---------------------------------------
#   port 80 -> port 80 on ANY healthy VM (each runs an Ingress controller on port 80)

resource "google_compute_address" "lb" {
  name   = "${local.name}-ip"
  region = var.region # static: the address stays the same when the VMs stop and start
}

# The VMs as one backend group.
resource "google_compute_instance_group" "nodes" {
  name      = "${local.name}-nodes"
  zone      = var.zone
  instances = google_compute_instance.node[*].self_link
  named_port {
    name = "http"
    port = 80
  }
}

# A VM only gets web traffic while its Ingress answers on port 80: a dead VM drops out by itself.
resource "google_compute_region_health_check" "ingress" {
  name                = "${local.name}-ingress"
  region              = var.region
  check_interval_sec  = 5
  timeout_sec         = 5
  healthy_threshold   = 2
  unhealthy_threshold = 2
  tcp_health_check {
    port = 80
  }
}

resource "google_compute_region_backend_service" "web" {
  name                  = "${local.name}-web"
  region                = var.region
  protocol              = "TCP"
  load_balancing_scheme = "EXTERNAL" # a regional external passthrough network load balancer
  health_checks         = [google_compute_region_health_check.ingress.id]
  backend {
    group          = google_compute_instance_group.nodes.id
    balancing_mode = "CONNECTION"
  }
}

resource "google_compute_forwarding_rule" "http" {
  name                  = "${local.name}-http"
  region                = var.region
  ip_address            = google_compute_address.lb.address
  ip_protocol           = "TCP"
  port_range            = "80"
  load_balancing_scheme = "EXTERNAL"
  backend_service       = google_compute_region_backend_service.web.id
}
