#!/usr/bin/env bash
# Run Flight Control tests 2-5 against the local airline, each on a fresh database.
# Usage, from the repository root: bash results/run-tests.sh <output-dir> [seed]
set -euo pipefail
out=${1:?output dir}; seed=${2:-4340}
mkdir -p "$out"
for t in 2 3 4 5; do
  (cd airline && docker compose down -v >/dev/null 2>&1 && docker compose up -d --build >/dev/null 2>&1)
  until curl -fsS http://localhost:8080/health >/dev/null 2>&1; do sleep 2; done
  echo "test $t: start $(date -u +%FT%TZ)"
  uv run flightcontrol test --url http://localhost:8080 --test "$t" --seed "$seed" --json > "$out/test-$t.json" || echo "test $t: exit $?"
  echo "test $t: done $(date -u +%FT%TZ)"
done
