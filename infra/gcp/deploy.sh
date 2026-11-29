#!/usr/bin/env bash
# Put StoryCloud on the Google Cloud cluster that infra/terraform built.
# RUN IN: Google Cloud Shell (it has Docker, gcloud and terraform), from the project folder, AFTER
# "terraform apply". Safe to run again after a code change (it rebuilds and re-applies).
#
#   bash infra/gcp/deploy.sh
#
# Steps: wait until the 3 nodes have built their cluster -> switch on the step-7 add-ons
# (CloudNativePG, KEDA, metrics-server) -> build the 2 images here and import them on EVERY node
# (there is no registry yet) -> copy the project to node 1 -> run k8s/deploy.sh there.
# In a git checkout only tracked files are copied (commit or "git add" first); an uploaded zip is
# copied whole, minus build output, secrets and Terraform state.
set -euo pipefail
cd "$(dirname "$0")/../.."
ZONE=${ZONE:-europe-west2-a}
PREFIX=${PREFIX:-storycloud-k8s}
N=${NODES:-3}
NODE1="$PREFIX-node1"
ssh_to() { local vm=$1; shift; gcloud compute ssh "$vm" --zone "$ZONE" --tunnel-through-iap --quiet --command "$*"; }
scp_to() { gcloud compute scp "$1" "$2:~" --zone "$ZONE" --tunnel-through-iap --quiet; }

echo "== project $(gcloud config get-value project 2>/dev/null), zone $ZONE"

# 1. the .env with the database password (created once, kept in Cloud Shell, never committed)
if [ ! -f .env ]; then
  echo "== creating .env with a random database password"
  cp .env.example .env
  sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 16)/" .env
fi

# 2. the cluster builds itself (cloud-init); wait for it
echo "== waiting for the 3 nodes (cloud-init installs MicroK8s and joins them: ~5-10 min after apply)"
for i in $(seq 1 60); do
  READY=$(ssh_to "$NODE1" "sudo microk8s kubectl get nodes --no-headers 2>/dev/null | grep -c ' Ready' || true" 2>/dev/null || echo 0)
  echo "   nodes Ready: $READY / $N"
  [ "$READY" -ge "$N" ] 2>/dev/null && break
  [ "$i" = 60 ] && { echo "the cluster did not form: read /var/log/storycloud-setup.log on each node"; exit 1; }
  sleep 20
done

# 3. step 7 add-ons (no-ops when already on)
echo "== add-ons: metrics-server, community, cloudnative-pg, keda"
ssh_to "$NODE1" "sudo microk8s enable metrics-server >/dev/null; sudo microk8s enable community >/dev/null; \
  sudo microk8s enable cloudnative-pg >/dev/null; sudo microk8s enable keda >/dev/null; sudo microk8s status | head -20"

# 4. images: build here, import on every node
echo "== building images (first time ~5-10 min)"
docker build -t storycloud:dev .
docker build -t storycloud-web:dev ./web
docker save storycloud:dev storycloud-web:dev | gzip > /tmp/storycloud-images.tar.gz
for n in $(seq 1 "$N"); do
  vm="$PREFIX-node$n"
  echo "== importing images on $vm"
  scp_to /tmp/storycloud-images.tar.gz "$vm"
  ssh_to "$vm" "gunzip -c storycloud-images.tar.gz | sudo microk8s ctr image import --platform linux/amd64 - >/dev/null \
    && rm storycloud-images.tar.gz && sudo microk8s ctr images ls -q | grep storycloud"
done
rm -f /tmp/storycloud-images.tar.gz

# 5. the project (tracked files only) + .env to node 1, then the normal deploy script
echo "== copying the project to $NODE1"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git ls-files -z | tar czf /tmp/storycloud-src.tar.gz --null -T -
else  # uploaded as a zip (no git): copy the folder, minus build output, secrets and state
  tar czf /tmp/storycloud-src.tar.gz --exclude=./.git --exclude='*/node_modules' --exclude=./web/.next \
    --exclude=./chosen --exclude=./mine --exclude=./.env --exclude='./infra/terraform/.terraform' \
    --exclude='./infra/terraform/*.tfstate*' --exclude='./infra/terraform/terraform.tfvars' --exclude='./infra/terraform/tfplan' .
fi
scp_to /tmp/storycloud-src.tar.gz "$NODE1"
scp_to .env "$NODE1"
rm -f /tmp/storycloud-src.tar.gz
echo "== deploying (first time: PostgreSQL cluster + model download take several minutes)"
ssh_to "$NODE1" "rm -rf storycloud && mkdir storycloud && tar xzf storycloud-src.tar.gz -C storycloud && mv .env storycloud/.env \
  && rm storycloud-src.tar.gz && cd storycloud && sudo bash k8s/deploy.sh"

IP=$(terraform -chdir=infra/terraform output -raw public_ip 2>/dev/null || echo "<terraform output public_ip>")
echo
echo "DONE. App: http://$IP/   (give Ollama a few minutes to download the model on each node)"
echo "Check:  python3 tools/smoke_test.py --base http://$IP --grafana \"\""
echo "Pods:   gcloud compute ssh $NODE1 --zone $ZONE --tunnel-through-iap --command 'sudo microk8s kubectl -n storycloud get pods -o wide'"
