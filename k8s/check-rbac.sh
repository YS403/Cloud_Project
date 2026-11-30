#!/usr/bin/env bash
# Prove that every StoryCloud account can do exactly what it needs and nothing more.
# "kubectl auth can-i --as=<account>" asks the API server's own RBAC check, without running any pod.
#   bash k8s/check-rbac.sh        (inside Ubuntu, or on a Google Cloud node with sudo)
k() { /snap/bin/microk8s kubectl "$@"; }
pass=0; fail=0
check() {  # check <account> <expected yes|no> <verb> <resource> <namespace> <why>
  got=$(k auth can-i "$3" "$4" -n "$5" --as="$1" 2>/dev/null)
  if [ "$got" = "$2" ]; then mark="OK  "; pass=$((pass+1)); else mark="FAIL"; fail=$((fail+1)); fi
  printf "%s %-4s %-7s %-14s in %-11s (%s)\n" "$mark" "$got" "$3" "$4" "$5" "$6"
}
APP=system:serviceaccount:storycloud:default        # api, web, orchestrator, agents, redis
PROM=system:serviceaccount:storycloud:prometheus    # monitoring: finds pods to scrape

echo "== app pods (they talk to PostgreSQL and Redis, never to the Kubernetes API)"
check $APP no  get    secrets      storycloud "the database password"
check $APP no  list   pods         storycloud "no view of the cluster"
check $APP no  delete deployments  storycloud "can't remove the app"
check $APP no  delete pods         storycloud "can't kill other pods"
check $APP no  create deployments  storycloud "can't start anything"
check $APP no  create rolebindings storycloud "can't give itself more power"
check $APP no  get    secrets      kube-system "nothing outside its namespace"

echo "== Prometheus (read-only discovery)"
check $PROM yes list   pods        storycloud "find the pods to scrape"
check $PROM yes list   nodes       ""         "container CPU/RAM per node"
check $PROM no  get    secrets     storycloud "no secrets"
check $PROM no  delete pods        storycloud "read-only"
check $PROM no  create deployments storycloud "read-only"
check $PROM no  create clusterrolebindings "" "can't give itself more power"

echo
echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
