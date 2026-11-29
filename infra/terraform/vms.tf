# The 3 VMs. Each one runs cloud-init.yaml on first boot: install MicroK8s, then
# node 1 starts the cluster and nodes 2-3 join it (with the shared one-time token).

resource "google_compute_instance" "node" {
  count        = var.node_count
  name         = "${local.name}-node${count.index + 1}"
  machine_type = var.machine_type
  zone         = var.zone
  tags         = [local.tag]
  labels       = local.labels

  boot_disk {
    initialize_params {
      image = var.image
      size  = var.disk_gb
      type  = "pd-balanced"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.nodes.id
    network_ip = local.ips[count.index]
    # no access_config block = NO public IP: web comes in through the load balancer, SSH through
    # IAP, and outbound traffic leaves through Cloud NAT
  }

  # Ubuntu's Google Cloud images run cloud-init, which reads the "user-data" metadata key.
  metadata = {
    user-data = templatefile("${path.module}/cloud-init.yaml", {
      first     = count.index == 0
      leader_ip = local.ips[0]
      token     = random_password.join_token.result
      channel   = var.microk8s_channel
    })
  }

  service_account {
    scopes = ["cloud-platform"] # what the VM may call is decided by IAM, not by scopes
  }

  allow_stopping_for_update = true

  # the VMs need the internet at first boot (snap install), so NAT must exist first
  depends_on = [google_compute_router_nat.nat, google_compute_firewall.internal]

  # the image family's newest image changes over time: don't rebuild VMs just because Ubuntu
  # published one; and the join script only matters at first boot
  lifecycle {
    ignore_changes = [boot_disk[0].initialize_params[0].image, metadata["user-data"]]
  }
}

# No automatic shutdown: stop the VMs by hand when you are not using them (stopped = no CPU cost;
# the disks, the static IP and Cloud NAT still cost a little):
#   gcloud compute instances stop  storycloud-k8s-node1 storycloud-k8s-node2 storycloud-k8s-node3 --zone europe-west2-a
#   gcloud compute instances start storycloud-k8s-node1 storycloud-k8s-node2 storycloud-k8s-node3 --zone europe-west2-a
