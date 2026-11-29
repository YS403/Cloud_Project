#!/usr/bin/env bash
# DELETE the old StoryCloud deployment (K3s on cp-1 / w-1 / w-2) to free the disks and the vCPU
# quota for the new cluster. RUN IN: Google Cloud Shell, AFTER old-project-backup.sh, and only
# once the backup file is on your PC.
#
#   bash infra/gcp/old-project-teardown.sh
#
# Deletes ONLY these (the names made by the old create-gcp.sh):
#   VMs cp-1, w-1, w-2 (and their boot disks, which hold the old database and registry)
#   firewall rules storycloud-internal, storycloud-ssh-iap, storycloud-web
#   subnet storycloud-subnet, network storycloud-net
# It does NOT delete the project, IAM roles, or anything named storycloud-k8s-* (the new cluster).
# THIS CANNOT BE UNDONE: it asks you to type the project id first.
set -uo pipefail
ZONE=${ZONE:-europe-west2-a}
REGION=${REGION:-europe-west2}
PROJECT=$(gcloud config get-value project 2>/dev/null)
VMS=(cp-1 w-1 w-2)
RULES=(storycloud-internal storycloud-ssh-iap storycloud-web)

echo "Project: $PROJECT"
echo "Will delete, if they exist:"
for v in "${VMS[@]}"; do
  gcloud compute instances describe "$v" --zone "$ZONE" --format='value(name,status,machineType.basename())' 2>/dev/null \
    | sed 's/^/  VM        /' || true
done
for f in "${RULES[@]}"; do
  gcloud compute firewall-rules describe "$f" --format='value(name)' 2>/dev/null | sed 's/^/  firewall  /' || true
done
gcloud compute networks subnets describe storycloud-subnet --region "$REGION" --format='value(name,ipCidrRange)' 2>/dev/null \
  | sed 's/^/  subnet    /' || true
gcloud compute networks describe storycloud-net --format='value(name)' 2>/dev/null | sed 's/^/  network   /' || true
echo
# Refuse to delete unless a COMPLETE database backup exists (pg_dump's last line is "dump complete").
GOOD=""
for b in ~/storycloud-old-backup-*.tar.gz; do
  [ -f "$b" ] || continue
  if tar xzf "$b" -O --wildcards '*/storycloud-db.sql.gz' 2>/dev/null | zcat 2>/dev/null | tail -n 5 \
     | grep -q "PostgreSQL database dump complete"; then GOOD=$b; fi
done
if [ -n "$GOOD" ]; then
  echo "Complete backup found: $GOOD"
elif [ "${FORCE:-0}" = 1 ]; then
  echo "WARNING: no complete backup found, going on because FORCE=1."
else
  echo "STOP: no COMPLETE backup (~/storycloud-old-backup-*.tar.gz with a finished database dump)."
  echo "Run infra/gcp/old-project-backup.sh first. Nothing was deleted."
  exit 1
fi
echo "Have you DOWNLOADED the backup to your PC? This cannot be undone."
read -r -p "Type the project id ($PROJECT) to delete, anything else to cancel: " answer
[ "$answer" = "$PROJECT" ] || { echo "Cancelled. Nothing was deleted."; exit 1; }

echo "== deleting VMs (boot disks go with them)"
for v in "${VMS[@]}"; do
  gcloud compute instances describe "$v" --zone "$ZONE" >/dev/null 2>&1 \
    && gcloud compute instances delete "$v" --zone "$ZONE" --delete-disks=all --quiet
done
echo "== deleting firewall rules"
for f in "${RULES[@]}"; do
  gcloud compute firewall-rules describe "$f" >/dev/null 2>&1 && gcloud compute firewall-rules delete "$f" --quiet
done
echo "== deleting subnet and network"
gcloud compute networks subnets describe storycloud-subnet --region "$REGION" >/dev/null 2>&1 \
  && gcloud compute networks subnets delete storycloud-subnet --region "$REGION" --quiet
gcloud compute networks describe storycloud-net >/dev/null 2>&1 && gcloud compute networks delete storycloud-net --quiet

echo
echo "== what is left in the project"
gcloud compute instances list
gcloud compute disks list
gcloud compute networks list
