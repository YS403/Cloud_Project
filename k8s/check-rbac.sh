#!/usr/bin/env bash
# Prove the persona-controller can do exactly what it needs and nothing more.
# "kubectl auth can-i --as=<account>" asks the API server's own RBAC check, without running any pod.
#   bash k8s/check-rbac.sh        (inside Ubuntu, or on a Google Cloud node with sudo)
k() { /snap/bin/microk8s kubectl "$@"; }
SA=system:serviceaccount:storycloud:persona-controller
pass=0; fail=0
check() {  # check <expected yes|no> <verb> <resource> <namespace> <why>
  got=$(k auth can-i "$2" "$3" -n "$4" --as="$SA" 2>/dev/null)
  if [ "$got" = "$1" ]; then mark="OK  "; pass=$((pass+1)); else mark="FAIL"; fail=$((fail+1)); fi
  printf "%s %-4s %-7s %-20s in %-20s (%s)\n" "$mark" "$got" "$2" "$3" "$4" "$5"
}
echo "== what the persona-controller may do"
check yes create deployments        storycloud-personas "start a character's agent"
check yes delete deployments        storycloud-personas "remove it when the story ends"
check yes patch  deployments/scale  storycloud-personas "scale to zero on pause"
check yes list   pods               storycloud-personas "see which pod plays whom"
echo "== what it must NOT be able to do"
check no  delete pods               storycloud-personas "pods are only touched via their Deployment"
check no  delete deployments        storycloud          "the core app (api, orchestrator, agents)"
check no  delete statefulsets       storycloud          "PostgreSQL and Redis"
check no  get    secrets            storycloud          "the database password"
check no  get    secrets            storycloud-personas "no secrets anywhere"
check no  create deployments        default             "any other namespace"
check no  create roles              storycloud-personas "giving itself more power"
check no  create rolebindings       storycloud-personas "giving itself more power"
echo "== persona pods' own account (default in storycloud-personas)"
got=$(k auth can-i list pods -n storycloud-personas --as=system:serviceaccount:storycloud-personas:default 2>/dev/null)
[ "$got" = no ] && { echo "OK   no   (persona pods can't use the API; they don't even get a token)"; pass=$((pass+1)); } \
                || { echo "FAIL $got persona pods can use the API"; fail=$((fail+1)); }
echo "== $pass passed, $fail failed"
[ "$fail" = 0 ]
