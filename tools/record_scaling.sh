#!/usr/bin/env bash
# Record DYNAMIC SCALING as evidence: every few seconds, how many copies each agent role has (and
# what KEDA asks for), how many pods run on each node, and each node's CPU and memory.
# Run it while a story is being written (best with the real model), next to Grafana.
#
# RUN ON node 1, from the project folder, only when you choose to (stop with Ctrl+C):
#   sudo bash tools/record_scaling.sh                  # every 5 s, until Ctrl+C
#   sudo EVERY=10 DURATION=900 bash tools/record_scaling.sh
# Output: scaling-<time>.csv (one row per role per sample) and nodes-<time>.csv, in the current folder.
set -uo pipefail
K=${KUBECTL:-microk8s kubectl}
NS=storycloud
EVERY=${EVERY:-5}
DURATION=${DURATION:-0}           # 0 = until Ctrl+C
STAMP=$(date +%Y%m%d-%H%M%S)
ROLES_CSV=scaling-$STAMP.csv
NODES_CSV=nodes-$STAMP.csv
echo "time,deployment,ready,desired,hpa_desired" > "$ROLES_CSV"
echo "time,node,cpu,cpu_pct,memory,memory_pct,storycloud_pods" > "$NODES_CSV"
END=$(( $(date +%s) + DURATION ))
echo "recording to $ROLES_CSV and $NODES_CSV every ${EVERY}s (Ctrl+C to stop)"
while :; do
  t=$(date +%T)
  # desired copies according to the autoscaler (KEDA makes one HPA per ScaledObject: keda-hpa-<name>)
  declare -A hpa=()
  while read -r name target desired; do
    hpa[$target]=$desired
  done < <($K -n $NS get hpa --no-headers -o custom-columns=N:.metadata.name,T:.spec.scaleTargetRef.name,D:.status.desiredReplicas 2>/dev/null)
  $K -n $NS get deploy --no-headers -o custom-columns=N:.metadata.name,R:.status.readyReplicas,D:.spec.replicas 2>/dev/null \
    | while read -r name ready desired; do
        [ "$ready" = "<none>" ] && ready=0
        echo "$t,$name,$ready,$desired,${hpa[$name]:-}" >> "$ROLES_CSV"
      done
  pods=$($K -n $NS get pods --no-headers -o custom-columns=NODE:.spec.nodeName 2>/dev/null | sort | uniq -c)
  $K top nodes --no-headers 2>/dev/null | while read -r node cpu cpup mem memp; do
      n=$(echo "$pods" | awk -v n="$node" '$2 == n {print $1}')
      echo "$t,$node,$cpu,$cpup,$mem,$memp,${n:-0}" >> "$NODES_CSV"
    done
  # one readable line on screen: copies per agent role
  echo "$t  $($K -n $NS get deploy --no-headers -o custom-columns=N:.metadata.name,R:.status.readyReplicas 2>/dev/null \
    | awk '/-agent/ {sub("-agent","",$1); printf "%s=%s ", $1, ($2=="<none>"?0:$2)}')"
  unset hpa
  [ "$DURATION" -gt 0 ] && [ "$(date +%s)" -ge "$END" ] && break
  sleep "$EVERY"
done
echo "saved $ROLES_CSV and $NODES_CSV"
