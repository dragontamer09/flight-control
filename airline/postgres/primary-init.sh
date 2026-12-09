#!/bin/bash
# Runs once, when the booking primary initializes an empty volume.
# Synchronous replication is set with ALTER SYSTEM so it takes effect on the
# server's real start. During initialization no standby exists yet, so a
# synchronous setting would make every commit wait forever.
set -euo pipefail

psql -v ON_ERROR_STOP=1 -v password="$REPLICATION_PASSWORD" \
  --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD :'password';
SELECT pg_create_physical_replication_slot('standby_slot');
ALTER SYSTEM SET synchronous_standby_names = 'FIRST 1 (standby)';
ALTER SYSTEM SET synchronous_commit = 'on';
SQL

echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
