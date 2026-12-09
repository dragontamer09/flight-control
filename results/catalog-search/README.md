# Catalog search comparison

The workload makes read-only `GET /search` calls with the grader's weighted
origin–destination pairs, dates across 2027 and 2028, and its passenger-count
distribution. Each layout runs the same 6,000 requests three times after a
600-request warm-up per run. The seed is 4340, and 16 concurrent workers reuse
HTTP connections. Results include end-to-end HTTP latency and elapsed-time
throughput. The booking pair and indexes are the same in both layouts. The
catalog connection budget is 24 per layout, with 12 per node in the split.

## Repeat the comparison

Generate the 2028 catalog using the [airline instructions](../../airline/README.md#add-a-second-catalog-year).
Use a fresh Compose project for the benchmark and stop it between layouts.
Run these commands from the repository root. Start each workload after `/health`
returns `200`.

```sh
export COMPOSE_PROJECT_NAME=airline-catalog-bench AIRLINE_PORT=18080
url=http://localhost:18080

docker compose -f airline/compose.yaml -f airline/compose.one-catalog.yaml up -d --build
curl --retry 40 --retry-all-errors --retry-delay 1 --max-time 2 -fsS "$url/health"
uv run python results/catalog_benchmark.py --url "$url" --nodes 1 --out results/catalog-search/1-node.json
docker compose -f airline/compose.yaml -f airline/compose.one-catalog.yaml exec -T app python - \
  < results/catalog_query_plan.py > results/catalog-search/1-node-plan.txt
docker compose -f airline/compose.yaml -f airline/compose.one-catalog.yaml down

docker compose -f airline/compose.yaml up -d --build
curl --retry 40 --retry-all-errors --retry-delay 1 --max-time 2 -fsS "$url/health"
uv run python results/catalog_benchmark.py --url "$url" --nodes 2 --out results/catalog-search/2-node.json
docker compose -f airline/compose.yaml exec -T app python - \
  < results/catalog_query_plan.py > results/catalog-search/2-node-plan.txt
docker compose -f airline/compose.yaml down

uv run --with matplotlib==3.11.2 python results/catalog_chart.py results/catalog-search
```

The JSON files include every measured latency and SHA-256 hashes of the query
sequence and responses. The plan files show the nodes that received the first-leg
and connection batches and the output of `EXPLAIN (ANALYZE, BUFFERS)` for the
actual statements. The app chooses the node before executing each statement, so
the routing appears in the plan headings and PostgreSQL shows the local scans.

## Measurements

The December 9 runs used airline commit `156c54e` on Fedora 45 with an Intel
Core Ultra X7 358H, 16 logical CPUs, and 30.9 GiB of RAM available to Docker.
The stack used Docker 29.10.1, Compose 5.8.1, and PostgreSQL 17.12. The two
catalog CSVs total 31.9 MiB and contain 350,784 flights. The `flights` table and
indexes occupy 65.1 MiB in the one-node layout and 32.0 and 32.1 MiB on the two
nodes. Both layouts returned identical results for the entire query sequence.

| Catalog layout | Flights per node | Requests/s | p50 latency | p95 latency |
| --- | ---: | ---: | ---: | ---: |
| One node | 350,784 | 386.6 | 40.7 ms | 56.8 ms |
| Two nodes | 175,392 | 314.4 | 50.5 ms | 69.4 ms |

Each number is the median of three runs. The two-node layout handled 18.7% fewer
requests per second and had 22.1% higher p95 latency on this host. [Chart](catalog-search.png)

Both layouts use the origin-and-date index for first legs. The BOI–JFK example
uses the connection index on its one owning node. For the wider LAX–ATL query,
the one-node plan ran a parallel scan that finished in 11.0 ms. The split sent
two sequential connection batches, each using a local sequential scan, at
9.8 and 9.9 ms. These plans show why smaller shards did not help that request.
The end-to-end measurements also include the additional catalog round trip when
a search needs both nodes. [One-node plan](1-node-plan.txt) · [Two-node plan](2-node-plan.txt)
