# Booking recovery after manual failover

Recovery time and lost confirmed bookings when the booking primary stops during booking traffic (#34). The failover is `airline/failover.sh` (#33), on the synchronous primary and standby pair (#32).

## What ran

Each run:

1. Rebuilds the pair from empty volumes (`docker compose down -v`, `docker compose up -d --build`).
2. Starts 8 client threads. Each one repeats search, hold and book on random routes and 2027 dates, with seed 4340 + run number. Like Flight Control, a client waits at most 2 s and retries a booking with an unknown outcome (timeout, connection error, 5xx) with the same idempotency key.
3. After 20 s, runs `failover.sh`, which stops `db` and promotes `db-standby`.
4. Sends traffic for 30 s more, then compares the client log with the `bookings` table on the new primary.

Repeat from the repository root, with Docker running:

```sh
uv run python results/recovery.py --runs 5 --out results/recovery
uv run --with matplotlib python results/recovery_chart.py results/recovery
```

## Definitions

All times come from the host clock.

- **Start:** the send time of the first client request (search, hold or booking) that failed after `failover.sh` began. This is when clients first see the outage. It came 0.29 to 0.35 s after the script's first timestamp, because `docker compose stop` takes that long to reach the primary.
- **End:** the first confirmed booking response (`201`) to a request sent after `docker compose stop db` returned. The old primary was down then, so the new primary committed that booking.
- **Recovery time:** end minus start.
- **Lost confirmed booking:** a `booking_id` that the client received with `201`, and that is missing or not `confirmed` on the new primary.

## Results

2026-12-09 UTC, airline at the `main` commit after #33, on the same machine as `results/p2-baseline` (Intel Core i7-13620H, 16 GB RAM, Windows 11, Docker 29.9.3).

| Run | Recovery time | Failover script | Failed requests | Confirmed bookings | On new primary | Lost | Bookings retried |
|---|---|---|---|---|---|---|---|
| 1 | 3.03 s | 3.64 s | 12 | 5,340 | 5,340 | 0 | 7 |
| 2 | 3.02 s | 3.38 s | 11 | 5,091 | 5,091 | 0 | 3 |
| 3 | 3.01 s | 2.91 s | 15 | 5,212 | 5,212 | 0 | 1 |
| 4 | 3.02 s | 2.99 s | 12 | 5,218 | 5,218 | 0 | 0 |
| 5 | 3.00 s | 3.35 s | 16 | 5,308 | 5,308 | 0 | 5 |

- Mean recovery time: 3.01 s. Lost confirmed bookings: 0 of 26,169.
- Every booking with an unknown outcome got a final answer when it was retried with its key. No key stayed unresolved.
- The new primary holds exactly the bookings that the clients saw confirmed. Synchronous replication means a booking is confirmed only after the standby has it.
- Recovery time varies by only 0.03 s across runs, less than the failover script's duration varies (2.91 to 3.64 s). The recovery may follow the app's connection pool reconnect schedule more than the promotion itself. This is not verified.

## Booking latency before and after the failover

Booking response times from the same 5 runs, taken from `run-<n>-bookings.jsonl` (`received` minus `sent`, successful bookings only). "Before" is every booking sent before the primary stopped (`primary_stopped`). "After" is every booking sent after the end of recovery (`end`). The outage between them is the recovery time above.

| Phase | Bookings | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| Before the failover | 10,414 | 33.7 ms | 48.9 ms | 70.5 ms |
| After recovery | 15,731 | 32.0 ms | 43.9 ms | 65.0 ms |

- Bookings are as fast on the new primary as on the old one.
- After the failover the new primary has no standby, so its commits no longer wait for replication. Latency did not drop much. With both servers on one machine, the replication wait seems to be small. This is not verified.
- The client log records only bookings, so there are no search or hold latencies.

## Files

- `summary.json`: the numbers per run, the timestamps and the failover output.
- `run-<n>-bookings.jsonl`: every booking attempt and every failed request, in send order.
- `recovery-time.png`: the chart.
