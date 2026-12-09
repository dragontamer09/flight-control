"""Run with docker compose exec -T app python - < results/catalog_query_plan.py."""

from contextlib import ExitStack
from datetime import date

import psycopg
from psycopg.rows import dict_row

from catalog_store import CONNECTIONS, CONNECTION_LEGS_SQL, FIRST_LEGS_SQL, HOSTS, ORIGIN_NODE
from search import connection_windows


def explain(connection, query, params):
    for row in connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + query, params):
        print(row["QUERY PLAN"])


def main():
    with ExitStack() as stack:
        connections = [
            stack.enter_context(psycopg.connect(**settings, row_factory=dict_row))
            for settings in CONNECTIONS
        ]
        for host, connection in zip(HOSTS, connections, strict=True):
            size = connection.execute("""
                SELECT count(*) AS flights, pg_total_relation_size('flights') AS table_and_indexes_bytes
                FROM flights
            """).fetchone()
            print(f"{host}: {size} · PostgreSQL {connection.info.parameter_status('server_version')}")

        for origin, destination, day in [("BOI", "JFK", date(2027, 3, 15)), ("LAX", "ATL", date(2027, 12, 31))]:
            first_node = ORIGIN_NODE[origin]
            print(f"\n{origin} -> {destination} on {day}: first legs on {HOSTS[first_node]}")
            connection = connections[first_node]
            explain(connection, FIRST_LEGS_SQL, (origin, day))
            first_legs = connection.execute(FIRST_LEGS_SQL, (origin, day)).fetchall()
            for node, legs in sorted(connection_windows(first_legs, origin, destination).items()):
                print(f"\nSecond legs on {HOSTS[node]} ({len(legs)} windows)")
                params = (*map(list, zip(*legs)), destination)
                explain(connections[node], CONNECTION_LEGS_SQL, params)


if __name__ == "__main__":
    main()
