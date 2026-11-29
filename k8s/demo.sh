#!/usr/bin/env bash
# Step 6c demos: show Kubernetes keeping StoryCloud healthy. Run INSIDE Ubuntu (WSL) or on a Google Cloud node (with sudo):
#   bash k8s/demo.sh heal      # delete a pod -> the Deployment replaces it (self-healing)
#   bash k8s/demo.sh scale     # add critic pods -> they share the work (horizontal scaling)
#   bash k8s/demo.sh votes     # how many vote jobs each critic pod took
#   bash k8s/demo.sh rollout   # restart the API one pod at a time while a reader keeps polling (zero downtime)
# Each demo prints timestamps so the video / report has real numbers.
set -e
k() { /snap/bin/microk8s kubectl -n storycloud "$@"; }
API="http://$(hostname -I | awk '{print $1}')/api"
ts() { date +%H:%M:%S.%N | cut -c1-12; }
alive_agents() { curl -s --max-time 5 "$API/agents" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(len(d))' 2>/dev/null || echo "?"; }

heal() {
  local app=${1:-plot-agent}
  echo "== self-healing: delete the $app pod and time the replacement"
  local old; old=$(k get pod -l app="$app" -o name | head -1)
  echo "$(ts)  agents alive (heartbeats): $(alive_agents)"
  echo "$(ts)  deleting $old"
  local t0; t0=$(date +%s.%N)
  k delete "$old" --wait=false
  # wait for a NEW pod (different name) to be Ready
  until new=$(k get pod -l app="$app" --field-selector=status.phase=Running -o name | grep -v "${old#pod/}" | head -1) \
        && [ -n "$new" ] && k wait --for=condition=Ready "$new" --timeout=5s >/dev/null 2>&1; do sleep 0.5; done
  local t1; t1=$(date +%s.%N)
  echo "$(ts)  replacement $new is Ready after $(python3 -c "print(round($t1-$t0,1))") s"
  sleep 4   # one heartbeat period
  echo "$(ts)  agents alive (heartbeats): $(alive_agents)"
  k get pods -l app="$app" -o wide
  echo "== the Deployment's ReplicaSet saw 0 of 1 pods and created a new one; nobody had to do anything."
}

scale() {
  local n=${1:-3}
  echo "== horizontal scaling: critic-agent 1 -> $n replicas"
  k scale deployment/critic-agent --replicas="$n"
  k rollout status deployment/critic-agent --timeout=180s
  k get pods -l app=critic-agent -o wide
  sleep 4
  echo "$(ts)  agents alive (heartbeats): $(alive_agents)"
  echo "== all $n critics read the same Redis consumer group, so each vote job goes to exactly one of them."
  echo "   watch who votes:  microk8s kubectl -n storycloud logs -f -l app=critic-agent --prefix"
  echo "   scale back:       microk8s kubectl -n storycloud scale deployment/critic-agent --replicas=1"
}

rollout() {  # rollout [deployment] [url path]   default: api, /api/health
  local dep=${1:-api} path=${2:-/api/health}
  local url="${API%/api}$path"
  echo "== rolling update of $dep while a 'reader' polls $path every 0.2 s"
  local log; log=$(mktemp)
  ( while true; do
      echo "$(ts) $(curl -s --max-time 5 -o /dev/null -w '%{http_code}' "$url")" >>"$log"; sleep 0.2
    done ) &
  local poller=$!
  sleep 2
  echo "$(ts)  kubectl rollout restart deployment/$dep"
  k rollout restart deployment/"$dep"
  k rollout status deployment/"$dep" --timeout=180s
  sleep 2; kill $poller
  local total fail
  total=$(wc -l <"$log"); fail=$(grep -vc ' 200$' "$log" || true)
  echo "== $total requests during the update, $fail failed"
  echo "   answers by HTTP code (000 = no answer):"; awk '{print $2}' "$log" | sort | uniq -c | sed 's/^/   /'
  [ "$fail" -gt 0 ] && { echo "   the failures:"; grep -v ' 200$' "$log" | sed 's/^/   /'; }
  k get pods -l app="$dep" -o wide
  rm -f "$log"
}

votes() {
  echo "== vote jobs handled per critic pod (from each pod's log)"
  for pod in $(k get pod -l app=critic-agent -o name); do
    printf "  %-40s %s votes\n" "${pod#pod/}" "$(k logs "$pod" | grep -c ': vote sent' || true)"
  done
  echo "== Redis consumer group 'agents' on jobs:critic (name, pending jobs, idle ms):"
  k exec redis-0 -- redis-cli XINFO CONSUMERS jobs:critic agents | paste -sd' ' \
    | grep -o 'name [^ ]* pending [0-9]* idle [0-9]*' | sed 's/^/  /'
}

case "${1:-}" in
  heal) shift; heal "$@" ;;
  scale) shift; scale "$@" ;;
  rollout) shift; rollout "$@" ;;
  votes) votes ;;
  *) echo "usage: bash k8s/demo.sh heal [app] | scale [n] | votes | rollout [deployment] [path]"; exit 1 ;;
esac
