"""Run the same seeded read-only search workload against either catalog layout."""

import argparse
import asyncio
import hashlib
import json
import platform
import random
import statistics
from datetime import date
from pathlib import Path
from time import perf_counter

import httpx

from flightcontrol.catalog import get
from flightcontrol.workload import Demand


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def measure(client, queries, concurrency):
    pending = iter(enumerate(queries))
    latencies = [0.0] * len(queries)
    responses = [None] * len(queries)

    async def worker():
        for index, query in pending:
            started = perf_counter()
            response = await client.get("/search", params=query)
            latencies[index] = (perf_counter() - started) * 1000
            response.raise_for_status()
            responses[index] = digest(response.json()["itineraries"])

    started = perf_counter()
    async with asyncio.TaskGroup() as workers:
        for _ in range(concurrency):
            workers.create_task(worker())
    elapsed = perf_counter() - started
    return {
        "elapsed_seconds": elapsed,
        "requests_per_second": len(queries) / elapsed,
        "p50_ms": statistics.median(latencies),
        "p95_ms": statistics.quantiles(latencies, n=100, method="inclusive")[94],
        "response_sha256": digest(responses),
        "latencies_ms": [round(value, 4) for value in latencies],
    }


async def benchmark(args):
    rng = random.Random(args.seed)
    demand = Demand(get())
    start = date(2027, 1, 1)
    span_days = (date(2029, 1, 1) - start).days
    queries = []
    for _ in range(args.requests + args.warmup):
        query = demand.request(rng, start, span_days)
        queries.append({"origin": query.origin, "destination": query.destination,
                        "date": query.day.isoformat(), "passengers": query.pax})
    warmup, workload = queries[:args.warmup], queries[args.warmup:]
    runs = []
    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(base_url=args.url, limits=limits, timeout=10) as client:
        for index in range(1, args.repeats + 1):
            await measure(client, warmup, args.concurrency)
            run = await measure(client, workload, args.concurrency)
            run["run"] = index
            runs.append(run)
            print(f"Run {index}: {run['requests_per_second']:.1f} req/s, "
                  f"p50 {run['p50_ms']:.2f} ms, p95 {run['p95_ms']:.2f} ms", flush=True)
    if len({run["response_sha256"] for run in runs}) != 1:
        raise RuntimeError("The same query list returned different responses between repeats")
    return {"catalog_nodes": args.nodes, "seed": args.seed, "concurrency": args.concurrency,
            "requests": args.requests, "warmup_requests": args.warmup, "host_platform": platform.platform(),
            "request_sha256": digest(workload), "runs": runs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--nodes", required=True, type=int, choices=(1, 2))
    parser.add_argument("--seed", type=int, default=4340)
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--requests", type=int, default=6000)
    parser.add_argument("--warmup", type=int, default=600)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if min(args.requests, args.warmup, args.repeats) < 2 or args.concurrency < 1:
        parser.error("Use at least two requests, warmup requests and repeats, and positive concurrency")
    data = asyncio.run(benchmark(args))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
