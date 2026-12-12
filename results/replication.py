"""Compare synchronous and asynchronous replication of the booking database.

Every run rebuilds the pair from empty volumes, sends the booking traffic of
results/recovery.py, crashes the primary, promotes the standby, and compares the
client's log of confirmed bookings with the new primary. Run N uses the same seed
in every setting.

Modes
- sync: synchronous_standby_names = 'FIRST 1 (standby)', the airline's setting.
- async: synchronous_standby_names = ''. Nothing else changes.

Failures
- crash: SIGKILL the primary. A clean stop would hide the difference, because
  PostgreSQL sends its remaining WAL to the standby before it exits.
- partition: disconnect the standby from the network for --partition seconds,
  then SIGKILL the primary.

Measurements (times from the host clock)
- Commit latency: time of COMMIT alone for a one-row insert, from one extra
  connection in the app container while the booking traffic runs, before the failure.
- Booking latency: client time of POST /bookings answered 201 before the failure.
- Recovery time: from the kill command to the first 201 for a booking sent after
  the kill completed, so only the new primary can have committed it.
- Lost confirmed booking: a booking_id the client received with 201 that is
  missing, or not confirmed, on the new primary.

Run from the repository root with Docker running:
    uv run python results/replication.py --crash 5 --partition-runs 3 --out results/replication
"""

import argparse
import gzip
import json
import random
import statistics
import subprocess
import threading
import time
from pathlib import Path

from recovery import AIRLINE, Log, compose, traveler, wait_healthy

PROBE = """
import json, time, psycopg
out = []
with psycopg.connect() as c:
    c.execute("CREATE TABLE IF NOT EXISTS commit_probe (id bigserial PRIMARY KEY, note text)")
    c.commit()
    end = time.monotonic() + %s
    while time.monotonic() < end:
        c.execute("INSERT INTO commit_probe (note) VALUES (repeat('x', 200))")
        start = time.perf_counter()
        c.commit()
        out.append(round((time.perf_counter() - start) * 1000, 3))
        time.sleep(0.01)
print(json.dumps(out))
"""


def psql(service, *statements):
    args = [part for s in statements for part in ("-c", s)]
    return compose("exec", "-T", service, "psql", "-U", "airline", "-d", "airline",
                   "-v", "ON_ERROR_STOP=1", "-Atq", *args).stdout.strip()


def set_mode(mode):
    if mode == "async":
        psql("db", "ALTER SYSTEM SET synchronous_standby_names = ''", "SELECT pg_reload_conf()")
    for _ in range(60):
        state = psql("db", "SELECT state, sync_state FROM pg_stat_replication")
        if state == f"streaming|{mode}":
            return
        time.sleep(0.5)
    raise RuntimeError(f"replication is {state!r}, expected {mode}")


def docker(*args):
    subprocess.run(["docker", *args], check=True, capture_output=True, text=True)


def percentile(values, p):
    return round(statistics.quantiles(values, n=100, method="inclusive")[p - 1], 2)


def one_run(base, mode, failure, seed, args):
    compose("down", "-v")
    compose("up", "-d", "--build")
    wait_healthy(base)
    set_mode(mode)
    standby = compose("ps", "-q", "db-standby").stdout.strip()
    log, stop = Log(), threading.Event()
    threads = [threading.Thread(target=traveler, args=(base, random.Random(seed * 100 + w), log, stop, w))
               for w in range(args.workers)]
    for t in threads:
        t.start()
    try:
        time.sleep(args.settle)
        probe = subprocess.run(["docker", "compose", "exec", "-T", "app", "python", "-"], cwd=AIRLINE,
                               input=PROBE % args.probe, capture_output=True, text=True, check=True)
        commits = json.loads(probe.stdout)
        failure_start = time.time()
        if failure == "partition":
            docker("network", "disconnect", "airline_default", standby)
            time.sleep(args.partition)
        kill = time.time()
        compose("kill", "db")
        killed = time.time()
        if failure == "partition":
            docker("network", "connect", "--ip", "10.234.56.11", "--alias", "db-standby",
                   "airline_default", standby)
        # The same fence and promotion as airline/failover.sh.
        compose("run", "--rm", "--no-deps", "--user", "postgres", "--entrypoint", "touch", "db",
                "/var/lib/postgresql/data/standby.signal")
        psql("db-standby", "SELECT pg_promote(wait => true)",
             "ALTER SYSTEM SET synchronous_standby_names = ''", "SELECT pg_reload_conf()")
        promoted = time.time()
        time.sleep(args.after)
    finally:
        stop.set()
        for t in threads:
            t.join()

    bookings = [e for e in log.events if e["kind"] == "booking"]
    confirmed = [e for e in bookings if e["status"] == 201]
    before = [(e["received"] - e["sent"]) * 1000 for e in confirmed if e["received"] < failure_start]
    end = min(e["received"] for e in confirmed if e["sent"] >= killed)
    rows = psql("db-standby", "SELECT booking_id, status FROM bookings").split()
    stored = dict(row.split("|") for row in rows)
    acked = {e["booking_id"] for e in confirmed}
    lost = {b for b in acked if stored.get(b) != "confirmed"}
    in_window = [e for e in confirmed if failure_start <= e["received"] and e["sent"] < killed]
    return {
        "mode": mode, "failure": failure, "seed": seed,
        "commit_p50_ms": percentile(commits, 50), "commit_p95_ms": percentile(commits, 95),
        "commit_samples": len(commits),
        "booking_p50_ms": percentile(before, 50), "booking_p95_ms": percentile(before, 95),
        "bookings_before": len(before),
        "recovery_s": round(end - kill, 3), "promoted_after_s": round(promoted - kill, 3),
        "confirmed_total": len(acked),
        "confirmed_from_failure_to_kill": len({e["booking_id"] for e in in_window}),
        "lost_confirmed": len(lost), "lost_booking_ids": sorted(lost),
        "unresolved_keys": len({e["key"] for e in bookings} -
                               {e["key"] for e in bookings if e["status"] is not None and e["status"] < 500}),
        "failure_start": failure_start, "kill": kill, "killed": killed, "commit_ms": commits,
    }, log.events


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--crash", type=int, default=5, help="crash runs per mode")
    parser.add_argument("--partition-runs", type=int, default=3, help="partition runs per mode")
    parser.add_argument("--partition", type=float, default=3, help="seconds without the standby link")
    parser.add_argument("--out", default="results/replication")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--settle", type=float, default=5)
    parser.add_argument("--probe", type=float, default=15)
    parser.add_argument("--after", type=float, default=15)
    parser.add_argument("--seed", type=int, default=4340)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    runs = []
    for failure, count in (("crash", args.crash), ("partition", args.partition_runs)):
        for n in range(1, count + 1):
            for mode in (("sync", "async") if n % 2 else ("async", "sync")):  # alternate the order
                result, events = one_run(args.url, mode, failure, args.seed + n, args)
                result["run"] = n
                runs.append(result)
                with gzip.open(out / f"{failure}-{mode}-{n}.jsonl.gz", "wt", encoding="utf-8") as f:
                    for e in sorted(events, key=lambda e: e["sent"]):
                        f.write(json.dumps(e) + "\n")
                print(f"{failure} {mode} {n}: commit p50 {result['commit_p50_ms']} p95 {result['commit_p95_ms']} ms, "
                      f"booking p50 {result['booking_p50_ms']} p95 {result['booking_p95_ms']} ms, "
                      f"recovery {result['recovery_s']} s, confirmed {result['confirmed_total']}, "
                      f"lost {result['lost_confirmed']}", flush=True)
                (out / "summary.json").write_text(json.dumps({"settings": vars(args), "runs": runs}),
                                                  encoding="utf-8")
    compose("down", "-v")
    compose("up", "-d", "--build")


if __name__ == "__main__":
    main()
