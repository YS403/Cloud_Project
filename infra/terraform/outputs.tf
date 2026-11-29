output "public_ip" {
  description = "The cluster's one public address: the app at http://<ip>/"
  value       = google_compute_address.lb.address
}

output "app_url" {
  value = "http://${google_compute_address.lb.address}/"
}

output "ssh" {
  description = "SSH to each VM through Identity-Aware Proxy (needs gcloud and the IAP tunnel role)"
  value = [for vm in google_compute_instance.node :
  "gcloud compute ssh ${vm.name} --zone ${vm.zone} --project ${var.project_id} --tunnel-through-iap"]
}

output "private_ips" {
  value = local.ips
}
