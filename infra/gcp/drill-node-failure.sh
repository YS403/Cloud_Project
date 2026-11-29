#!/usr/bin/env bash
# "Pull the plug" drill: STOP one whole VM while users are reading and a story is being written,
# and measure what users notice. RUN IN: Google Cloud Shell, only when you choose to.
#
#   bash infra/gcp/drill-node-failure.sh                       # stops storycloud-k8s-node2
#   VICTIM=storycloud-k8s-node3 bash infra/gcp/drill-node-failure.sh
#
# Don't pick node 1: this script reads the cluster through it. To show a DATABASE failover, pick
# the node that holds the PostgreSQL primary (printed at the start).
# Measures: failed reads (GET /api/stories every 0.5 s through the load balancer), the longest
# outage, the database mode over time (read-write / read-only), whether committed versions ever
# go DOWN (they must not), and how long until every Deployment is back at full strength.
# Output: ~/evidence/node-drill-<time>.txt. The stopped VM is started again at the end.
set -uo pipefail
ZONE=${ZONE:-europe-west2-a}
PREFIX=${PREFIX:-storycloud-k8s}
VICTIM=${VICTIM:-$PREFIX-node2}
NODE1="$PREFIX-node1"
AFTER=${AFTER:-120}            # seconds to keep probing after the VM is stopped
cd "$(dirname "$0")/../.."
IP=${IP:-$(terraform -chdir=infra/terraform output -raw public_ip)}
BASE="http://$IP"
k() { gcloud compute ssh "$NODE1" --zone "$ZONE" --tunnel-through-iap --quiet --command "sudo microk8s kubectl -n storycloud $*" 2>/dev/null; }
versions() { curl -s -m 5 "$BASE/api/stories" | python3 -c 'import sys,json; print(sum(s["version"] for s in json.load(sys.stdin)))' 2>/dev/null || echo "?"; }
mkdir -p ~/evidence
OUT=~/evidence/node-drill-$(date +%Y%m%d-%H%M%S).txt
PROBES=$(mktemp)

{
echo "# Node failure drill $(date -u +%FT%TZ): stopping $VICTIM, probing $BASE"
echo "## before"
k get pods -o wide --no-headers | awk '{print $1, $3, $7}'
echo "PostgreSQL primary: $(k get pods -l cnpg.io/cluster=pg,role=primary -o jsonpath='{.items[0].spec.nodeName}')"
V0=$(versions); echo "committed versions (sum over stories): $V0"
SID=$(curl -s -m 10 -X POST "$BASE/api/stories" -H 'content-type: application/json' \
  -d '{"title":"Node failure drill","premise":"The storm takes out half the harbour lights, one by one.","max_passages":5}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])' 2>/dev/null)
echo "story $SID started, so agents are working during the drill"

# the prober: one line per probe: time, HTTP status of a read, database mode
( while :; do
    t=$(date +%s.%N)
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 "$BASE/api/stories")
    mode=$(curl -s -m 3 "$BASE/api/health" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("database","?"))' 2>/dev/null || echo down)
    echo "$t $code $mode" >> "$PROBES"; sleep 0.5
  done ) &
PROBER=$!
sleep 15

echo; echo "## stopping $VICTIM at $(date -u +%T)"
T0=$(date +%s)
gcloud compute instances stop "$VICTIM" --zone "$ZONE" --quiet >/dev/null 2>&1 &
sleep "$AFTER"

echo "## waiting until every Deployment is back at full strength (max 10 min)"
for i in $(seq 1 120); do
  missing=$(k get deploy --no-headers | awk '{split($2,a,"/"); if (a[1]!=a[2]) print $1}')
  [ -z "$missing" ] && break
  sleep 5
done
echo "all Deployments full $(( $(date +%s) - T0 ))s after the stop began${missing:+ (still short: $missing)}"
kill $PROBER 2>/dev/null; wait $PROBER 2>/dev/null

echo; echo "## what users saw"
awk -v t0="$T0" '
  { n++; if ($2 != 200) { bad++; if (!start) start = $1; last = $1 } else if (start) { d = last - start + 0.5; if (d > worst) worst = d; start = 0 }
    modes[$3]++ }
  END { if (start) { d = last - start + 0.5; if (d > worst) worst = d }
        printf "probes %d, failed reads %d, longest outage %.1fs\n", n, bad, worst
        for (m in modes) printf "database mode %s: %d probes\n", m, modes[m] }' "$PROBES"
V1=$(versions); echo "committed versions before: $V0, after: $V1 (must never go down)"
echo "drill story $SID: version $(curl -s -m 5 "$BASE/api/stories/$SID" | python3 -c 'import sys,json; print(json.load(sys.stdin)["story"]["version"])' 2>/dev/null)"
k get pods -o wide --no-headers | awk '{print $1, $3, $7}'

echo; echo "## restarting $VICTIM"
gcloud compute instances start "$VICTIM" --zone "$ZONE" --quiet >/dev/null 2>&1
echo "$VICTIM started. Pods stay where they are until the next rollout; to spread them again:"
echo "  gcloud compute ssh $NODE1 --zone $ZONE --tunnel-through-iap --command 'sudo microk8s kubectl -n storycloud rollout restart deployment'"
} 2>&1 | tee "$OUT"
rm -f "$PROBES"
echo "saved: $OUT"
