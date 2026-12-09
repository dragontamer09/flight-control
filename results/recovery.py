"""Measure booking recovery time and lost confirmed bookings across a failover (#34).

Each run rebuilds the database pair from empty volumes, sends booking traffic,
runs airline/failover.sh during the traffic, and then compares the client's log
of confirmed bookings with the new primary.

Definitions (all times from the host clock):
- Start: the send time of the first client request (search, hold or booking)
  that failed after failover.sh began. This is when clients first see the outage.
  failover.sh prints its first timestamp about 0.5 s before the primary stops,
  because `docker compose stop` takes that long to reach it.
- End: the first confirmed booking response (201) to a request sent after
  `docker compose stop db` returned. The old primary is down then, so the
  booking was committed on the new primary.
- Recovery time: end - start.
- Lost confirmed booking: a booking_id the client received with 201 that is
  missing, or not confirmed, on the new primary.

Clients act like Flight Control: a 2 s timeout, and a booking with an unknown
outcome (timeout, connection error, 5xx) is retried with the same idempotency key.

Run from the repository root with Docker running:
    uv run python results/recovery.py --runs 5 --out results/recovery
"""

import argparse
import json
import random
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
AIRLINE = ROOT / "airline"
AIRPORTS = ["ATL", "BOI", "BOS", "DEN", "DFW", "JFK", "LAS", "LAX",
            "MSP", "ORD", "PDX", "PHX", "SEA", "SFO", "SLC"]
# On Windows, a bare "bash" can start WSL's bash, which has no docker; use the one on PATH.
BASH = shutil.which("bash") or "bash"
TIMEOUT = 2.0
RETRY_FOR = 60.0  # retry an unknown booking this long; a hold lasts 60 s


def compose(*args, check=True):
    return subprocess.run(["docker", "compose", *args], cwd=AIRLINE, check=check,
                          capture_output=True, text=True, encoding="utf-8")


def wait_healthy(base, limit=180):
    end = time.time() + limit
    while time.time() < end:
        try:
            if httpx.get(f"{base}/health", timeout=TIMEOUT).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("airline did not become healthy")


class Log:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def add(self, **event):
        with self.lock:
            self.events.append(event)


def traveler(base, rng, log, stop, worker):
    client = httpx.Client(base_url=base, timeout=TIMEOUT)
    n = 0
    while not stop.is_set():
        n += 1
        origin, destination = rng.sample(AIRPORTS, 2)
        date = f"2027-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        party = rng.randint(1, 2)
        kind, sent = "search", time.time()
        try:
            r = client.get("/search", params={"origin": origin, "destination": destination,
                                              "date": date, "passengers": party})
            if r.status_code == 200 and not r.json()["itineraries"]:
                continue
            if r.status_code == 200:
                itinerary = rng.choice(r.json()["itineraries"][:5])["itinerary_id"]
                kind, sent = "hold", time.time()
                r = client.post("/holds", json={"itinerary_id": itinerary, "passengers": party})
            status, error = r.status_code, None
        except httpx.HTTPError as exc:
            status, error = None, type(exc).__name__
        if status is None or status >= 500:
            log.add(kind=kind, sent=sent, received=time.time(), status=status, error=error)
            time.sleep(0.1)
            continue
        if kind != "hold" or status != 201:
            continue
        hold_id = r.json()["hold_id"]
        body = {"hold_id": hold_id, "payment_token": "tok_ok_recovery",
                "passengers": [{"name": f"Traveler {worker}-{n}-{i}"} for i in range(party)],
                "idempotency_key": f"w{worker}-{n}"}
        first = time.time()
        attempt = 0
        while True:  # retry an unknown outcome with the same key
            attempt += 1
            sent = time.time()
            try:
                r = client.post("/bookings", json=body)
                status, answer = r.status_code, r.json()
            except (httpx.HTTPError, ValueError) as exc:
                status, answer = None, {"error": type(exc).__name__}
            got = time.time()
            log.add(kind="booking", key=body["idempotency_key"], attempt=attempt,
                    sent=sent, received=got, status=status,
                    booking_id=answer.get("booking_id") if status == 201 else None,
                    error=answer.get("error"))
            if status is not None and status < 500:
                break
            if got - first > RETRY_FOR:
                break
            time.sleep(0.25)


def stamps(output):
    """Parse 'ISO-time message' lines printed by failover.sh."""
    out = {}
    for line in output.splitlines():
        head, _, message = line.partition(" ")
        if head.endswith("Z") and "T" in head:
            out[message] = datetime.fromisoformat(head.replace("Z", "+00:00")).timestamp()
    return out


def one_run(base, seed, workers, warmup, after):
    compose("down", "-v")
    compose("up", "-d", "--build")
    wait_healthy(base)
    log, stop = Log(), threading.Event()
    threads = [threading.Thread(target=traveler, args=(base, random.Random(seed * 100 + w), log, stop, w))
               for w in range(workers)]
    for t in threads:
        t.start()
    time.sleep(warmup)
    failover = subprocess.run([BASH, "failover.sh"], cwd=AIRLINE, capture_output=True,
                              text=True, encoding="utf-8")
    marks = stamps(failover.stdout)
    if failover.returncode != 0 or "GET /health answers 200: failover done" not in marks:
        stop.set()
        raise RuntimeError(f"failover.sh failed:\n{failover.stdout}\n{failover.stderr}")
    time.sleep(after)
    stop.set()
    for t in threads:
        t.join()

    script = marks["stop the primary (db)"]
    stopped = marks["fence db: add standby.signal"]  # printed when `docker compose stop db` returned
    done = marks["GET /health answers 200: failover done"]
    failed = [e for e in log.events if e["sent"] >= script and (e["status"] is None or e["status"] >= 500)]
    start = min(e["sent"] for e in failed) if failed else None
    bookings = [e for e in log.events if e["kind"] == "booking"]
    confirmed = [e for e in bookings if e["status"] == 201]
    after_stop = [e for e in confirmed if e["sent"] >= stopped]
    end = min(e["received"] for e in after_stop) if after_stop else None

    rows = compose("exec", "-T", "db-standby", "psql", "-U", "airline", "-d", "airline", "-Atc",
                   "SELECT booking_id, status FROM bookings").stdout.split()
    on_primary = dict(row.split("|") for row in rows)
    acked = {e["booking_id"] for e in confirmed}
    lost = sorted(b for b in acked if on_primary.get(b) != "confirmed")
    unresolved = sorted({e["key"] for e in bookings} -
                        {e["key"] for e in bookings if e["status"] is not None and e["status"] < 500})
    return {
        "seed": seed,
        "script_start": script,
        "primary_stopped": stopped,
        "script_done": done,
        "start": start,
        "end": end,
        "recovery_s": round(end - start, 3) if start and end else None,
        "start_after_script_s": round(start - script, 3) if start else None,
        "failover_script_s": round(done - script, 3),
        "failed_requests": len(failed),
        "confirmed_before_stop": sum(1 for e in confirmed if e["received"] < stopped),
        "confirmed_after_stop": len(after_stop),
        "confirmed_total": len(acked),
        "bookings_on_new_primary": len(on_primary),
        "lost_confirmed": len(lost),
        "lost_booking_ids": lost,
        "unknown_then_retried": len({e["key"] for e in bookings if e["attempt"] > 1}),
        "unresolved_keys": unresolved,
        "failover_output": failover.stdout,
    }, log.events


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", default="results/recovery")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--warmup", type=float, default=20)
    parser.add_argument("--after", type=float, default=30)
    parser.add_argument("--seed", type=int, default=4340)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summaries = []
    for run in range(1, args.runs + 1):
        summary, events = one_run(args.url, args.seed + run, args.workers, args.warmup, args.after)
        summary["run"] = run
        summaries.append(summary)
        with open(out / f"run-{run}-bookings.jsonl", "w", encoding="utf-8") as f:
            for e in sorted(events, key=lambda e: e["sent"]):  # every request that failed, every booking attempt
                f.write(json.dumps(e) + "\n")
        print(f"run {run}: recovery {summary['recovery_s']} s, script {summary['failover_script_s']} s, "
              f"confirmed {summary['confirmed_total']}, lost {summary['lost_confirmed']}, "
              f"retried {summary['unknown_then_retried']}, unresolved {len(summary['unresolved_keys'])}",
              flush=True)
    (out / "summary.json").write_text(json.dumps(
        {"workers": args.workers, "warmup_s": args.warmup, "after_s": args.after,
         "timeout_s": TIMEOUT, "runs": summaries}, indent=2), encoding="utf-8")
    compose("down", "-v")
    compose("up", "-d", "--build")


if __name__ == "__main__":
    main()
