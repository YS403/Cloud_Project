#!/usr/bin/env bash
# One-time cluster preparation (run inside Ubuntu/WSL; on Google Cloud, cloud-init already does this):
#   bash k8s/setup-cluster.sh
set -e
export PATH=$PATH:/snap/bin
microk8s status --wait-ready >/dev/null
# rbac: MicroK8s ships with RBAC OFF (--authorization-mode=AlwaysAllow = every pod may do anything).
# Found by k8s/check-rbac.sh: without it the persona-controller could read the DB password.
for addon in rbac dns hostpath-storage ingress metrics-server; do
  echo "== enabling $addon"
  microk8s enable "$addon" | tail -1
done
echo "== system pods"
microk8s kubectl get pods -A
