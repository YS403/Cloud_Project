#!/usr/bin/env bash
# Concurrency test of the commit rule (compare-and-set) on the REAL replicated PostgreSQL.
#
# N writers all read the same story version and race to commit the next passage with exactly the
# rule the orchestrator uses (app/store.py commit(): UPDATE stories ... WHERE version = base AND
# status = 'running', then the passage, in ONE statement/transaction). A loser re-reads and tries
# again, like a new round. Invariants checked:
#   - the story ends at version N, with N passages, versions 1..N, no gaps, no duplicates
#   - a second "passage 1" is refused by the primary key (story_id, version)
# It runs in a throw-away SCHEMA (cas_test) inside the storycloud database and drops it at the end,
# so the real stories are never touched. It goes through the pg-rw Service, i.e. the CloudNativePG
# primary with synchronous replication: the same path a real commit takes.
#
# RUN ON node 1 (or any node), from the project folder, only when you choose to:
#   sudo bash tools/cas_test.sh            # N=20 writers
#   sudo N=50 bash tools/cas_test.sh
set -euo pipefail
cd "$(dirname "$0")/.."
N=${N:-20}
K=${KUBECTL:-microk8s kubectl}
NS=storycloud
PG_PASS=$($K -n $NS get secret storycloud-secrets -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)

{
  # 1. the real schema, written to a file inside the test pod
  echo "cat > /tmp/schema.sql <<'SCHEMA_EOF'"
  cat db/init/01-schema.sql
  echo "SCHEMA_EOF"
  echo "N=$N"
  # 2. the race (POSIX sh, runs inside the postgres:17-alpine pod)
  cat <<'RACE'
set -e
export PGHOST=pg-rw PGUSER=storycloud PGDATABASE=storycloud
q() { PGOPTIONS="-c search_path=cas_test" psql -qtAX -v ON_ERROR_STOP=1 "$@"; }
psql -qtAX -c "DROP SCHEMA IF EXISTS cas_test CASCADE; CREATE SCHEMA cas_test;"
q -f /tmp/schema.sql >/dev/null
SID=$(q -c "INSERT INTO stories (title, premise, max_passages) VALUES ('cas test', 'a concurrency test story', 100000) RETURNING id")
: > /tmp/results
writer() {
  tries=0
  while :; do
    base=$(q -c "SELECT version FROM stories WHERE id = $SID")
    got=$(q -c "WITH up AS (UPDATE stories SET version = version + 1 WHERE id = $SID AND version = $base AND status = 'running' RETURNING version)
                INSERT INTO passages (story_id, version, text, agent_id, role) SELECT $SID, version, 'by writer $1', 'writer-$1', 'plot' FROM up RETURNING version")
    if [ -n "$got" ]; then echo "$1 $got $tries" >> /tmp/results; return; fi
    tries=$((tries + 1))   # lost the race: someone else committed this version first
  done
}
start=$(date +%s)
i=1; while [ $i -le $N ]; do writer $i & i=$((i + 1)); done
wait
secs=$(( $(date +%s) - start ))
version=$(q -c "SELECT version FROM stories WHERE id = $SID")
rows=$(q -c "SELECT count(*) FROM passages WHERE story_id = $SID")
distinct=$(q -c "SELECT count(DISTINCT version) FROM passages WHERE story_id = $SID")
maxv=$(q -c "SELECT max(version) FROM passages WHERE story_id = $SID")
conflicts=$(awk '{s += $3} END {print s + 0}' /tmp/results)
echo "writers=$N  final version=$version  passages=$rows  conflicts resolved by retry=$conflicts  time=${secs}s"
fail=0
if [ "$version" = "$N" ] && [ "$rows" = "$N" ] && [ "$distinct" = "$N" ] && [ "$maxv" = "$N" ]; then
  echo "PASS  $N concurrent commits -> versions 1..$N, no gaps, no lost updates, no duplicates"
else
  echo "FAIL  expected version/passages/distinct/max = $N, got $version/$rows/$distinct/$maxv"; fail=1
fi
if q -c "INSERT INTO passages (story_id, version, text, agent_id, role) VALUES ($SID, 1, 'duplicate', 'x', 'plot')" >/dev/null 2>&1; then
  echo "FAIL  a second passage 1 was accepted"; fail=1
else
  echo "PASS  a second passage 1 is refused by the primary key (story_id, version)"
fi
psql -qtAX -c "DROP SCHEMA cas_test CASCADE;"
exit $fail
RACE
} | $K -n $NS run cas-test --rm -i --restart=Never --quiet --image=postgres:17-alpine \
      --env="PGPASSWORD=$PG_PASS" --command -- sh -s
