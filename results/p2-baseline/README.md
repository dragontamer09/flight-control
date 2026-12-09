# Project 2 baseline: Flight Control tests 2-5

The A side of the Project 2 vs. Project 3 comparison (#26). Run the Project 3 side (#35) with the same grader commit, seed, script and machine.

## What ran

- Grader: this repository at `9ee2d00` (upstream Flight Control merged; the grader sends no API key).
- Airline: `airline/` at `9ee2d00`. This is the `project-2` tag with only the API key check removed. `git diff project-2 9ee2d00^ -- airline/` is empty.
- Seed: `4340`.
- Each test ran on a fresh database: `docker compose down -v`, then `docker compose up -d --build`.
- Date: 2026-12-09 UTC.

Repeat from the repository root, with Docker running:

```sh
bash results/run-tests.sh results/p2-baseline 4340
```

## Machine

- Intel Core i7-13620H, 10 cores / 16 threads, 16 GB RAM.
- Windows 11 Home, build 26300.
- Docker 29.9.3, Compose 5.7.0. The Docker VM has 16 CPUs and 7.6 GiB of memory.

## Results

| Test | Score | Summary | Travelers (ok / total) | Duration |
|---|---|---|---|---|
| 2 rush | 1.0 | highest passing step 40/s | 3191 / 3191 | 171 s |
| 3 last seat | 1.0 | 10 of 10 rounds exact | n/a | 4 s |
| 4 restart | 1.0 | back in 32 s, 100% correct after | 747 / 907 | 194 s |
| 5 audit | 1.0 | everything matches | 1780 / 1780 | 275 s |

All gates passed and no rule violations occurred. In test 4, the airline was down for 30 s. All 160 failed travelers failed with `search answered connect: RemoteProtocolError` during that window. No confirmed booking was lost, and all 425 travelers after recovery were correct. The full output is in `test-<n>.json`.
