#!/usr/bin/env bash
# Deploy (or update) StoryCloud on Kubernetes. Run inside Ubuntu/WSL from the project folder:
#   bash k8s/deploy.sh
# Safe to run again and again: "kubectl apply" makes the cluster match the files (declarative).
set -e
cd "$(dirname "$0")/.."
export PATH=$PATH:/snap/bin
K="microk8s kubectl"
microk8s status --wait-ready >/dev/null   # the API server restarts briefly after add-ons change
NS=storycloud

$K apply -f k8s/00-namespace.yaml

# Secrets from .env (never committed). "create --dry-run | apply" = create or update.
PG_PASS=$(grep '^POSTGRES_PASSWORD=' .env | cut -d= -f2- | tr -d '\r')
# Grafana's admin password: from .env if set, else a random one made once and kept in the Secret
GF_PASS=$(grep '^GRAFANA_PASSWORD=' .env | cut -d= -f2- | tr -d '\r')
[ -z "$GF_PASS" ] && GF_PASS=$($K -n $NS get secret storycloud-secrets -o jsonpath='{.data.GRAFANA_PASSWORD}' 2>/dev/null | base64 -d)
[ -z "$GF_PASS" ] && GF_PASS=$(head -c 18 /dev/urandom | base64 | tr -d '/+=')
# pg-rw = the CloudNativePG primary (writes); pg-r = any copy (the API's read fallback during a failover)
$K -n $NS create secret generic storycloud-secrets \
  --from-literal=POSTGRES_PASSWORD="$PG_PASS" \
  --from-literal=DATABASE_URL="postgresql://storycloud:${PG_PASS}@pg-rw:5432/storycloud" \
  --from-literal=DATABASE_RO_URL="postgresql://storycloud:${PG_PASS}@pg-r:5432/storycloud" \
  --from-literal=GRAFANA_PASSWORD="$GF_PASS" \
  --dry-run=client -o yaml | $K apply -f -
# the database login CloudNativePG creates (same user + password as before)
$K -n $NS create secret generic pg-app --type=kubernetes.io/basic-auth \
  --from-literal=username=storycloud --from-literal=password="$PG_PASS" \
  --dry-run=client -o yaml | $K apply -f -

# ConfigMaps made from the SQL files, so the YAML doesn't duplicate them
$K -n $NS create configmap db-init --from-file=db/init/ --dry-run=client -o yaml | $K apply -f -
$K -n $NS create configmap db-migrations --from-file=db/migrations/ --dry-run=client -o yaml | $K apply -f -
$K -n $NS create configmap db-scripts --from-file=db/migrate.sh --dry-run=client -o yaml | $K apply -f -
# monitoring: the same files the Compose stack uses (dashboards as code)
$K -n $NS create configmap prometheus-config --from-file=prometheus.yml=monitoring/prometheus-k8s.yml --dry-run=client -o yaml | $K apply -f -
$K -n $NS create configmap grafana-datasources --from-file=monitoring/grafana/provisioning/datasources/ --dry-run=client -o yaml | $K apply -f -
$K -n $NS create configmap grafana-providers --from-file=monitoring/grafana/provisioning/dashboards/ --dry-run=client -o yaml | $K apply -f -
$K -n $NS create configmap grafana-dashboards --from-file=monitoring/grafana/dashboards/ --dry-run=client -o yaml | $K apply -f -

# Redis became DISPOSABLE (a Deployment with no disk): remove the old StatefulSet and its disk.
if $K -n $NS get statefulset redis >/dev/null 2>&1; then
  echo "== Redis: StatefulSet -> disposable Deployment"
  $K -n $NS delete statefulset redis
  $K -n $NS delete pvc data-redis-0 --ignore-not-found
fi

$K apply -f k8s/01-config.yaml -f k8s/10-postgres.yaml -f k8s/11-redis.yaml

# PostgreSQL became a 3-instance CloudNativePG cluster. Wait until it has a primary + replicas.
echo "== waiting for the PostgreSQL cluster (first time: a few minutes)"
until [ "$($K -n $NS get cluster pg -o jsonpath='{.status.readyInstances}' 2>/dev/null)" -ge 1 ] 2>/dev/null; do sleep 5; done
$K -n $NS wait --for=condition=Ready cluster/pg --timeout=900s || echo "(not all instances ready yet - carrying on)"

# One-time move: copy the stories from the OLD single PostgreSQL (StatefulSet "postgres") into the
# cluster, then retire it. Its disk (data-postgres-0) is KEPT as a backup until you delete it.
if $K -n $NS get statefulset postgres >/dev/null 2>&1; then
  if [ "$($K -n $NS get statefulset postgres -o jsonpath='{.spec.replicas}')" != "0" ]; then
    HAS=$($K -n $NS exec pg-1 -c postgres -- psql -U postgres -d storycloud -tAc "SELECT to_regclass('public.stories')" 2>/dev/null || true)
    if [ -z "$HAS" ]; then
      # stop the writers first, so nothing is written to the old database after the copy
      $K -n $NS scale deployment orchestrator --replicas=0 2>/dev/null || true
      echo "== copying the data from the old PostgreSQL into the cluster (pg_dump | psql)"
      $K -n $NS delete pod pg-copy --ignore-not-found
      $K -n $NS run pg-copy --rm -i --restart=Never --image=postgres:17-alpine --env="PGPASSWORD=$PG_PASS" \
        --command -- sh -c "pg_dump -h postgres -U storycloud -d storycloud --no-owner --no-acl \
          | psql -h pg-rw -U storycloud -d storycloud -v ON_ERROR_STOP=1 -q && echo copied"
    fi
    echo "== retiring the old PostgreSQL (scaled to 0; disk data-postgres-0 kept as a backup)"
    $K -n $NS scale statefulset postgres --replicas=0
    MOVED=1
  fi
fi

# Jobs can't be changed once created: replace it so new migrations run
$K -n $NS delete job migrate ollama-pull --ignore-not-found
$K apply -f k8s/12-migrate-job.yaml

# Ollama became a DaemonSet (one per node, each with its own model copy). "apply" never deletes,
# so remove the old single Deployment, its shared disk and its download Job by hand (no-ops later).
$K -n $NS delete deployment ollama --ignore-not-found
$K -n $NS delete pvc ollama-models --ignore-not-found

# Persona agents were removed: take down their pool, controller, autoscaler and namespace (no-ops later)
$K -n $NS delete deployment persona-agent persona-controller --ignore-not-found
$K -n $NS delete scaledobject persona-agent --ignore-not-found 2>/dev/null || true
$K -n $NS delete serviceaccount persona-controller --ignore-not-found
$K -n $NS delete role persona-controller --ignore-not-found 2>/dev/null || true
$K -n $NS delete rolebinding persona-controller --ignore-not-found 2>/dev/null || true
$K delete namespace storycloud-personas --ignore-not-found --wait=false

# the app tier (step 6b), autoscaling (45) and monitoring (50) - applied when their files exist
for f in k8s/2*.yaml k8s/3*.yaml k8s/4*.yaml k8s/5*.yaml; do [ -f "$f" ] && $K apply -f "$f"; done

# after the move, restart everything that read the old DATABASE_URL (env vars are read at start)
if [ -n "$MOVED" ]; then
  $K -n $NS rollout restart deployment
fi

echo
$K -n $NS get pods,pvc,svc
