#!/usr/bin/env bash
# Manual failover of the booking database from db (primary) to db-standby.
# Run from the airline/ directory: bash failover.sh
# The app needs no change: it connects to whichever of db and db-standby accepts writes.
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows: keep container paths as written

port=${AIRLINE_PORT:-8080}
stamp() { date -u +%Y-%m-%dT%H:%M:%S.%3NZ; }

echo "$(stamp) stop the primary (db)"
docker compose stop db

# Fence the old primary: with standby.signal in its data directory it can start
# again only as a read-only standby, never as a second writable primary.
echo "$(stamp) fence db: add standby.signal"
docker compose run --rm --no-deps --user postgres --entrypoint touch db \
  /var/lib/postgresql/data/standby.signal

echo "$(stamp) promote db-standby"
docker compose exec -T db-standby psql -U airline -d airline -v ON_ERROR_STOP=1 -Atq \
  -c "SELECT pg_promote(wait => true)" \
  -c "ALTER SYSTEM SET synchronous_standby_names = ''" \
  -c "SELECT pg_reload_conf()" >/dev/null
# The standby copied synchronous_standby_names from the old primary. With no
# standby left, that setting would make every commit wait, so the new primary
# runs alone until the pair is rebuilt (docker compose down -v; docker compose up -d --build).

echo "$(stamp) wait for the app to reach the new primary"
until curl -fsS "http://localhost:$port/health" >/dev/null 2>&1; do sleep 0.2; done
echo "$(stamp) GET /health answers 200: failover done"
