#!/bin/bash
# Entry point of the booking standby. On an empty volume it copies the primary
# with pg_basebackup, then it starts PostgreSQL as a streaming hot standby.
# application_name=standby is the name in the primary's synchronous_standby_names.
set -euo pipefail

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  until pg_isready -q -h db -U replicator -d postgres; do sleep 1; done
  mkdir -p "$PGDATA"
  chown postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"
  gosu postgres env PGPASSWORD="$REPLICATION_PASSWORD" \
    pg_basebackup -h db -U replicator -D "$PGDATA" -X stream -R -S standby_slot
  echo "primary_conninfo = 'host=db user=replicator password=$REPLICATION_PASSWORD application_name=standby'" \
    >> "$PGDATA/postgresql.auto.conf"
fi

exec docker-entrypoint.sh postgres
