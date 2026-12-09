# Airline service

The airline is the API that Flight Control tests. It runs in Docker with
PostgreSQL. It also serves a front end. One command starts both.

## Prerequisites

- Docker with the Compose plugin. Verified with Docker 29.9.3 and Docker
  Compose v5.7.0 on Windows 11.
- `uv`, to run the Flight Control grader. Verified with uv 0.9.29.

## Start

From the `airline/` directory, run:

```sh
docker compose up -d --build
```

This builds the API and starts the booking database as two PostgreSQL 17
servers: a primary (`db`) and a synchronous standby (`db-standby`). Then it
starts the API. Compose waits for both database servers before it starts the
API. No other step is needed. See
[Booking database replication](#booking-database-replication).

Check that the API is up. Replace `8080` with your `AIRLINE_PORT` if you changed
it. The check fails with a 503 when the API cannot reach PostgreSQL.

```sh
curl -fsS http://localhost:8080/health
```

## URL

The base URL is `http://localhost:8080`. The API does not require a key.

To use another port, create `airline/.env`:

```sh
AIRLINE_PORT=8085
```

Then run `docker compose up -d --build` again. The table below lists every
setting.

## Front end

Open `http://localhost:8080/ui` in a browser. The page searches flights and
makes reservations.

## Run the Flight Control tests

From the repo root, run one test at a time:

```sh
uv run flightcontrol test --url http://localhost:8080 --test 1
```

Change `--test 1` to `--test 2`, `3`, `4`, or `5` to run the other tests. Use
your own `--url` if you changed the port. Add `--json` for
machine-readable output. Test 1 runs for 2 minutes. Use `--minutes <n>` to
change that.

## Reset data

Delete all bookings and holds, and keep the flights. Replace `8080` with your
`AIRLINE_PORT` if you changed it:

```sh
curl -fsS -X POST http://localhost:8080/admin/reset
```

Delete the database volume and all data. Then start again:

```sh
docker compose down -v
docker compose up -d --build
```

`docker compose down -v` deletes the `airline_data` and `airline_standby_data`
volumes. Use plain `docker compose down` to stop the stack and keep the data.

## Booking database replication

The booking database runs as a primary (`db`) and a hot standby (`db-standby`).
Each server has its own volume. The API connects only to the primary.

- On an empty volume, the primary runs
  [postgres/primary-init.sh](postgres/primary-init.sh). It creates the
  `replicator` role and the `standby_slot` replication slot, and it sets
  `synchronous_standby_names = 'FIRST 1 (standby)'` and
  `synchronous_commit = on`.
- On an empty volume, the standby runs
  [postgres/standby-entrypoint.sh](postgres/standby-entrypoint.sh). It copies the
  primary with `pg_basebackup` and then streams changes from the primary as
  `application_name=standby`.

Check that the standby is synchronous:

```sh
docker compose exec db psql -U airline -d airline -c "SELECT application_name, state, sync_state FROM pg_stat_replication;"
```

The result is one row: `standby | streaming | sync`.

A commit on the primary returns only after the standby has flushed the commit
to disk. If the standby is down, every commit waits:

- The transaction waits in `pg_stat_activity` with `wait_event = 'SyncRep'`.
  Other sessions do not see its changes.
- Holds, bookings, cancellations and `/admin/reset` do not answer until the
  standby is back. Searches and `GET /health` still answer.
- When the standby starts again, it catches up from the replication slot, and
  the waiting commits complete.

To see this, stop the standby, write on the primary, and start the standby
again:

```sh
docker compose stop db-standby
docker compose exec db psql -U airline -d airline -c "CREATE TABLE replication_probe (at timestamptz);"
docker compose start db-standby
docker compose exec db psql -U airline -d airline -c "DROP TABLE replication_probe;"
```

The `CREATE TABLE` command does not return until `docker compose start
db-standby` runs in another terminal. On 2026-12-09, an insert in this state
waited in `SyncRep` until the standby started, then returned in 7 s.

`statement_timeout` does not end this wait. A cancel does, for example
`pg_cancel_backend(pid)` or Ctrl+C in `psql`. The transaction then stays
committed on the primary but possibly not on the standby, and PostgreSQL
prints:

```text
WARNING:  canceling wait for synchronous replication due to user request
DETAIL:  The transaction has already committed locally, but might not have been replicated to the standby.
```

Treat that outcome as unknown.

## Public URL (optional)

Plain `docker compose up` keeps the airline local only. To make it reachable
over the internet, use the `tunnel` profile. It runs a Cloudflare quick tunnel.

The API has no key, so anyone with the tunnel URL can call every endpoint,
including `/admin/reset`. Run the tunnel only while you need it.

1. Start the airline with the tunnel:

   ```sh
   docker compose --profile tunnel up -d
   ```

2. Find the public URL. It has the form `https://<random>.trycloudflare.com`:

   ```sh
   docker compose logs tunnel
   ```

3. Submit that URL on the team page of the class site. The instructor must
   approve the exact URL. The class site only accepts `https` hosts under
   `trycloudflare.com`.

The URL changes every time the tunnel container is recreated. Submit the new
URL after a recreate. Keep the tunnel running during the restart test. Stop it
with `docker compose --profile tunnel down`.

## Configuration

Set these variables in an `airline/.env` file or in the shell before starting
Compose. The defaults are for local development.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AIRLINE_PORT` | `8080` | Host port. Use `http://localhost:<port>` as the local base URL. |
| `AIRLINE_DB_PASSWORD` | `local-airline-db` | Password used by the API and when PostgreSQL initializes a fresh volume. |
| `AIRLINE_REPLICATION_PASSWORD` | `local-airline-replication` | Password of the `replicator` role. It is set when the primary initializes a fresh volume. |

Compose publishes only the API on loopback. Changing the database password
variable on an existing volume also requires changing the password of the
PostgreSQL role.

Compose restarts the API container if its process exits. The `airline_data`
and `airline_standby_data` volumes survive `docker compose down` and a later
`docker compose up`.

## Stack decision for the paper

- **Python 3.12 and FastAPI** use the same language and web framework as the
  grader. FastAPI gives us request validation and JSON responses for the API.
- **PostgreSQL and Psycopg** give us database transactions and row-level locks.
  A hold or booking updates both legs of an itinerary in one transaction, while reservations for unrelated flights can proceed
  concurrently. PostgreSQL adds a separate process and connection management.
  Compose handles startup and gives the database a persistent volume.

## Shared API behavior

Requests need no API key. Errors use string `error` and `detail` fields, including
validation errors (`422`), unknown routes (`404`), and unexpected failures
(`500`). Unexpected failures are logged on the server; their details are not
returned to clients. Every response includes
`Server-Timing: app;dur=<milliseconds>`. There is no rate limiter.

Body models use strict types so wrong JSON types are rejected rather than
coerced (for example, `"2"` is not an integer). `RequestModel` in `app.py` is
the strict base model; the endpoint models in `seats.py` use strict field types.
Query parameters arrive as text and need their own validation. Responses use
UTC timestamps ending in `Z`, dates in `YYYY-MM-DD` form, and integer cents for
money.

Run the shared API regression check from the repository root with
`python -m pytest tests/test_airline_api.py` in an environment containing
`airline/requirements.txt`, `httpx`, and `pytest`. It uses test-only routes and
does not require PostgreSQL or catalog loading.
