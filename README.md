# Flight Control

Flight Control is the traffic generator and grader for Projects 2 and 3 in
COMP 4340/6340 (Advanced Database Systems) at Northwest Nazarene University.

Each team builds an airline booking service that follows
[CONTRACT.md](CONTRACT.md) and runs it on their own machine. Flight Control
connects to it at `localhost` and plays the part of thousands of travelers.
It searches, holds seats, books, cancels and audits, and it checks every
answer against its own record of what happened.

## Project 3: reproduce our results

Our airline is in [airline/](airline/). [airline/README.md](airline/README.md)
explains each part. Every command below starts from a fresh clone, with Docker
(with the Compose plugin) and `uv` installed.

### Get the code

```sh
git clone https://github.com/dragontamer09/flight-control
cd flight-control
uv sync
```

### Start the airline

```sh
cd airline
docker compose down -v          # optional: start from empty volumes
docker compose up -d --build
curl -fsS http://localhost:8080/health
cd ..
```

Compose starts the API, the booking primary (`db`) and its synchronous standby
(`db-standby`). The first start loads the catalog, so the API takes a few
seconds to answer. If `curl` fails, wait and run it again. Check that replication is
synchronous (one row, `standby | streaming | sync`):

```sh
docker compose -f airline/compose.yaml exec db psql -U airline -d airline -c "SELECT application_name, state, sync_state FROM pg_stat_replication;"
```

### Load the catalog

The first start loads the 2027 catalog (175,224 flights) from
`airline/catalog/`. Check the count:

```sh
docker compose -f airline/compose.yaml exec db psql -U airline -d airline -Atc "SELECT count(*) FROM flights;"
```

TODO (#28, #30): the command that loads the extra year (2028) and splits the
catalog across the two catalog nodes.

### Repeat the search comparison

TODO (#31): the one-node vs. two-node search workload, the query plan, and the
chart.

### Repeat the failover and recovery test

One manual failover (stop the primary, fence it, promote the standby). See
[Failover](airline/README.md#failover):

```sh
cd airline && bash failover.sh && cd ..
```

After a failover, rebuild the pair before the next run:

```sh
cd airline && docker compose down -v && docker compose up -d --build && cd ..
```

The full measurement: 5 runs of booking traffic with a failover in each, then
the chart. It rebuilds the pair before each run. About 7 minutes. See
[results/recovery/README.md](results/recovery/README.md) for the definitions
and our results. The commands write to `results/recovery-rerun`, so our
results stay as committed:

```sh
uv run python results/recovery.py --runs 5 --out results/recovery-rerun
uv run --with matplotlib python results/recovery_chart.py results/recovery-rerun
```

### Repeat the A/B load tests (Flight Control tests 2-5)

Both sides use the same grader code, seed 4340, and a fresh database for each
test. Each side takes about 11 minutes. Run both sides on the same machine.

Project 2 (the A side): the `p2-baseline` tag is the Project 2 airline with
only the API key check removed. See
[results/p2-baseline/README.md](results/p2-baseline/README.md):

```sh
(cd airline && docker compose down -v --remove-orphans)
git checkout p2-baseline
bash results/run-tests.sh results/p2-rerun 4340
(cd airline && docker compose down -v --remove-orphans)
git checkout main
```

`--remove-orphans` removes `db-standby` and the network, which the Project 2
Compose file does not know. Compare `results/p2-rerun` with
`results/p2-baseline`.

Project 3 (the B side), on `main`:

```sh
bash results/run-tests.sh results/p3 4340
```

TODO (#35): the Project 3 results and the A/B chart.

`results/run-tests.sh` writes `test-<n>.json` for tests 2, 3, 4 and 5 into the
folder you give it. Run the commands in Git Bash on Windows, or in any shell on
macOS and Linux.

## For students

Read [CONTRACT.md](CONTRACT.md) first. It is the whole specification. How you
build the airline behind it is up to you.

Start with the Getting started section of the contract. It runs a small toy
airline from `examples/` and shows Flight Control calling it, one line per
call, so you can see the whole loop work before you write anything.

Run every test on your own machine against your airline on `localhost`.
Flight Control's command-line grader needs no public URL, tunnel, Docker
Compose setup, `.env`, or admin password.

```
git clone https://github.com/enochlev/flight-control
cd flight-control
uv sync
uv run flightcontrol test --url http://localhost:8080 --test 1 --verbose
```

`--test` takes 1 to 5. Use `--seed` to run a test with a different seed.

## What is in this repository

| Path | What it is |
|---|---|
| `CONTRACT.md` | the API every airline serves, and how to get started |
| `examples/toy_airline.py` | a demo airline with no database, for seeing the loop work |
| `src/flightcontrol/catalog.py` | builds the flight catalog from a fixed seed |
| `src/flightcontrol/oracle.py` | the rules for a valid itinerary |
| `src/flightcontrol/workload.py` | travelers, and the checks on every answer |
| `src/flightcontrol/grading.py` | tests 1 to 5 |
| `src/flightcontrol/engine.py` | the process that sends all traffic |
| `src/flightcontrol/web.py` | the web site |

## Optional instructor dashboard

The dashboard is separate from the command-line grader. To try it locally,
run `uv run flightcontrol web` and `uv run flightcontrol engine` in separate
terminals from the repository root. Set `FC_DEV=1` in both terminals and set
`FC_ADMIN_PASSWORD` in the web terminal. Open
`http://127.0.0.1:8000/admin` and sign in as `admin`. Create a team, save
your airline's localhost URL on the team page, and approve it in the dashboard.
Use `FC_DEV=1` only for a trusted local dashboard.

For a hosted dashboard, Docker Compose can run the web and engine processes
with a shared SQLite file. Copy `.env.example` to `.env`, set
`FC_ADMIN_PASSWORD`, and configure `FC_PUBLIC_URL` and
`FC_ALLOWED_HOST_SUFFIXES` for your deployment. The domain list is empty
by default.

```bash
docker compose up -d --build
```

The container publishes the dashboard at `127.0.0.1:8000`. Serve it over
HTTPS if you make it public. For hosted runs, Flight Control only calls an
instructor-approved HTTPS URL on an explicitly allowed domain that resolves
to a public address. Flight Control never follows redirects.
