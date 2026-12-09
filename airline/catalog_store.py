import csv
import os
from contextlib import ExitStack
from hashlib import file_digest

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from db import CATALOG_DIR, FLIGHT_COLUMNS, LOAD_LOCK_ID, SEAT_SCHEMA, copy_csv, flight_catalog_paths

ORIGINS_A = frozenset({"ATL", "DFW", "LAS", "LAX", "MSP", "ORD", "PDX"})
ORIGINS_B = frozenset({"BOI", "BOS", "DEN", "JFK", "PHX", "SEA", "SFO", "SLC"})
HOSTS = tuple(os.environ.get("AIRLINE_CATALOG_HOSTS", "catalog-a").split(","))
if len(HOSTS) not in (1, 2) or len(set(HOSTS)) != len(HOSTS) or not all(HOSTS):
    raise ValueError("AIRLINE_CATALOG_HOSTS must name one or two distinct catalog hosts")

ORIGIN_NODE = {airport: 0 for airport in ORIGINS_A}
ORIGIN_NODE.update(dict.fromkeys(ORIGINS_B, len(HOSTS) - 1))

CONNECTIONS = [{"host": host, "hostaddr": ""} for host in HOSTS]
catalog_pools = [
    ConnectionPool(
        min_size=2 // len(HOSTS), max_size=24 // len(HOSTS), timeout=5, open=False,
        kwargs={**settings, "row_factory": dict_row}, check=ConnectionPool.check_connection,
    )
    for settings in CONNECTIONS
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS airports (
    code text PRIMARY KEY,
    city text NOT NULL,
    lat double precision NOT NULL,
    lon double precision NOT NULL,
    tz text NOT NULL,
    hub boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS flights (
    flight_id text PRIMARY KEY,
    flight_number text NOT NULL,
    origin text NOT NULL REFERENCES airports (code),
    destination text NOT NULL REFERENCES airports (code),
    scheduled_departure timestamptz NOT NULL,
    scheduled_arrival timestamptz NOT NULL,
    origin_local_date date NOT NULL,
    capacity integer NOT NULL,
    base_fare_cents integer NOT NULL,
    distance_mi integer NOT NULL
);
CREATE INDEX IF NOT EXISTS flights_origin_date ON flights (origin, origin_local_date);
CREATE INDEX IF NOT EXISTS flights_connection ON flights (origin, destination, scheduled_departure);
"""

FIRST_LEGS_SQL = """
SELECT flight_id, destination, scheduled_departure, scheduled_arrival, base_fare_cents
FROM flights WHERE origin = %s AND origin_local_date = %s
"""

CONNECTION_LEGS_SQL = """
SELECT leg.first_id, f.flight_id, f.scheduled_arrival, f.base_fare_cents
FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::timestamptz[])
     AS leg(first_id, origin, earliest, latest)
JOIN flights f ON f.origin = leg.origin AND f.destination = %s
    AND f.scheduled_departure BETWEEN leg.earliest AND leg.latest
"""


def loaded_fingerprint(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS loaded_catalog (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton), fingerprint text NOT NULL
        )
    """)
    row = connection.execute("SELECT fingerprint FROM loaded_catalog").fetchone()
    return row[0] if row else None


def load_catalog():
    paths = flight_catalog_paths()
    airports_path = CATALOG_DIR / "airports.csv"
    fingerprint = [f"{airport}:{node}" for airport, node in sorted(ORIGIN_NODE.items())]
    for path in [airports_path, *paths]:
        with path.open("rb") as source:
            fingerprint.append(f"{path.name}:{file_digest(source, 'sha256').hexdigest()}")
    fingerprint = "\n".join(fingerprint)

    with psycopg.connect() as booking, ExitStack() as stack:
        booking.execute("SELECT pg_advisory_xact_lock(%s)", (LOAD_LOCK_ID,))
        catalogs = [stack.enter_context(psycopg.connect(**settings)) for settings in CONNECTIONS]
        versions = [loaded_fingerprint(connection) for connection in [booking, *catalogs]]
        if all(version == fingerprint for version in versions):
            return

        # Renaming the old table preserves the inventory values and the hold-leg foreign key.
        if booking.execute("SELECT to_regclass('flights')").fetchone()[0] is not None:
            booking.execute("""
                ALTER TABLE flights RENAME TO flight_inventory;
                ALTER TABLE flight_inventory DROP COLUMN flight_number, DROP COLUMN origin,
                    DROP COLUMN destination, DROP COLUMN scheduled_departure, DROP COLUMN scheduled_arrival,
                    DROP COLUMN origin_local_date, DROP COLUMN base_fare_cents, DROP COLUMN distance_mi;
                DROP TABLE airports;
            """)
        booking.execute(SEAT_SCHEMA)
        booking.execute("""
            CREATE TEMP TABLE inventory_load (flight_id text PRIMARY KEY, capacity integer NOT NULL)
            ON COMMIT DROP
        """)
        for connection in catalogs:
            connection.execute(SCHEMA)
            connection.execute("TRUNCATE flights, airports")
            copy_csv(connection, "airports", airports_path)

        with ExitStack() as copies:
            inventory = copies.enter_context(booking.cursor().copy("COPY inventory_load FROM STDIN"))
            schedules = [
                copies.enter_context(connection.cursor().copy(f"COPY flights ({FLIGHT_COLUMNS}) FROM STDIN"))
                for connection in catalogs
            ]
            for path in paths:
                with path.open(newline="") as source:
                    rows = csv.reader(source)
                    if next(rows) != FLIGHT_COLUMNS.split(", "):
                        raise ValueError(f"Unexpected flight columns in {path.name}")
                    for row in rows:
                        schedules[ORIGIN_NODE[row[2]]].write_row(row)
                        inventory.write_row((row[0], row[7]))

        if booking.execute("""
            SELECT EXISTS (SELECT flight_id, capacity FROM flight_inventory
                           EXCEPT SELECT flight_id, capacity FROM inventory_load)
        """).fetchone()[0]:
            raise ValueError("The catalog inputs removed an existing inventory flight or changed its capacity")
        booking.execute("""
            INSERT INTO flight_inventory (flight_id, capacity) SELECT flight_id, capacity FROM inventory_load
            ON CONFLICT (flight_id) DO NOTHING
        """)
        booking.execute("ANALYZE flight_inventory")
        for connection in catalogs:
            connection.execute("ANALYZE flights")

        # The booking transaction commits last. Interrupted loads are detected by the fingerprints.
        for connection in [booking, *catalogs]:
            connection.execute("""
                INSERT INTO loaded_catalog (fingerprint) VALUES (%s)
                ON CONFLICT (singleton) DO UPDATE SET fingerprint = excluded.fingerprint
            """, (fingerprint,))
