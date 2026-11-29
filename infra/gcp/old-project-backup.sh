#!/usr/bin/env bash
# BACK UP the old StoryCloud deployment (the K3s one on cp-1 / w-1 / w-2) before it is deleted.
# RUN IN: Google Cloud Shell, in the project that holds cp-1. It changes nothing except starting
# cp-1 for a few minutes (and stopping it again).
#
#   bash infra/gcp/old-project-backup.sh
#
# What it saves, into ~/storycloud-old-backup-<date>.tar.gz:
#   storycloud-db.sql.gz   a full pg_dump of the old PostgreSQL (every story, version, character)
#   evidence/              the drill and test output kept in Cloud Shell (~/evidence), if any
#   cluster-info.txt       nodes, pods and services as they were (for the report)
# Then download it to your PC with:  cloudshell download ~/storycloud-old-backup-<date>.tar.gz
set -euo pipefail
ZONE=${ZONE:-europe-west2-a}
VM=${VM:-cp-1}                       # the old data VM: K3s server + PostgreSQL
NS=${NS:-storycloud}
STAMP=$(date +%Y%m%d-%H%M)
OUT=~/storycloud-old-backup-$STAMP
SSH=(gcloud compute ssh "$VM" --zone "$ZONE" --tunnel-through-iap --quiet --command)

echo "== project: $(gcloud config get-value project 2>/dev/null)"
gcloud compute instances describe "$VM" --zone "$ZONE" --format='value(name,status)' \
  || { echo "VM $VM not found in zone $ZONE: nothing to back up"; exit 1; }

STATUS=$(gcloud compute instances describe "$VM" --zone "$ZONE" --format='value(status)')
STARTED=0
if [ "$STATUS" != "RUNNING" ]; then
  echo "== starting $VM (it was $STATUS); w-1 and w-2 stay stopped, PostgreSQL lives on $VM"
  gcloud compute instances start "$VM" --zone "$ZONE" --quiet
  STARTED=1
fi

echo "== waiting for SSH and the PostgreSQL pod (up to ~5 min)"
for i in $(seq 1 30); do
  if "${SSH[@]}" "kubectl -n $NS wait --for=condition=Ready pod/postgres-0 --timeout=10s" >/dev/null 2>&1; then
    echo "   postgres-0 is ready"; break
  fi
  [ "$i" = 30 ] && { echo "postgres-0 never became ready: check with: ${SSH[*]} 'kubectl -n $NS get pods'"; exit 1; }
  sleep 10
done

mkdir -p "$OUT"
echo "== dumping the database"
"${SSH[@]}" "kubectl -n $NS exec postgres-0 -- pg_dump -U story -d storycloud --no-owner --no-acl" 2>/dev/null \
  | gzip > "$OUT/storycloud-db.sql.gz"
# pg_dump writes this line LAST: without it the dump was cut off (a dropped SSH session, a full disk ...)
if ! zcat "$OUT/storycloud-db.sql.gz" | tail -n 5 | grep -q "PostgreSQL database dump complete"; then
  echo "FAILED: the dump is incomplete ($OUT/storycloud-db.sql.gz has no 'dump complete' line)."
  echo "Nothing will be deleted. Run this script again (keep the Cloud Shell tab open until it ends)."
  exit 1
fi
TABLES=$(zcat "$OUT/storycloud-db.sql.gz" | grep -c "^CREATE TABLE" || true)
echo "   ok: $TABLES tables, $(du -h "$OUT/storycloud-db.sql.gz" | cut -f1) compressed"

echo "== cluster snapshot (text only, no secrets)"
"${SSH[@]}" "kubectl get nodes -o wide; echo; kubectl -n $NS get pods,svc,pvc,hpa -o wide" > "$OUT/cluster-info.txt" 2>/dev/null || true

if [ -d ~/evidence ]; then
  echo "== copying ~/evidence"
  cp -r ~/evidence "$OUT/evidence"
fi

tar czf "$OUT.tar.gz" -C ~ "$(basename "$OUT")"
rm -rf "$OUT"
echo
echo "BACKUP READY: $OUT.tar.gz ($(du -h "$OUT.tar.gz" | cut -f1))"
echo "Download it to your PC now:   cloudshell download $OUT.tar.gz"

if [ "$STARTED" = 1 ]; then
  echo "== stopping $VM again"
  gcloud compute instances stop "$VM" --zone "$ZONE" --quiet
fi
