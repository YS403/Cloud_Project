#!/bin/sh
# Applies every db/migrations/*.sql in order. Each file is idempotent, so running this on
# every start is safe. (Bigger projects use a tool such as Alembic or Flyway that also
# records which migrations ran.)
set -e
# wait until the database really accepts connections (up to 60 s)
i=0
until psql -tAc "SELECT 1" >/dev/null 2>&1; do
  i=$((i + 1)); [ $i -ge 30 ] && { echo "database not reachable"; exit 1; }
  echo "waiting for the database..."; sleep 2
done
# A brand-new database (Kubernetes: CloudNativePG starts empty) gets the base schema first.
# (Docker Compose's postgres image runs db/init/ by itself, so this finds the table and skips.)
if [ -f /init/01-schema.sql ] && [ -z "$(psql -tAc "SELECT to_regclass('public.stories')")" ]; then
  echo "empty database: applying the base schema"
  psql -v ON_ERROR_STOP=1 -q -f /init/01-schema.sql
fi
for f in /migrations/*.sql; do
  echo "applying $f"
  psql -v ON_ERROR_STOP=1 -q -f "$f"
done
echo "migrations done"
