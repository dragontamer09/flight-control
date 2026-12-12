from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

CATALOG_DIR = Path(__file__).parent / "catalog"
LOAD_LOCK_ID = 4340
FLIGHT_COLUMNS = (
    "flight_id, flight_number, origin, destination, scheduled_departure, scheduled_arrival, "
    "origin_local_date, capacity, base_fare_cents, distance_mi"
)

def check_connection(connection):
    """Check a connection before a request gets it; on failure, drop every broken idle one.

    After a failover every idle connection points at the stopped primary. The pool
    checks one per attempt and backs off 1 s, 2 s, 4 s between attempts, so the
    first request would wait out the 5 s timeout. pool.check() discards them all
    at once and starts their replacements.
    """
    try:
        ConnectionPool.check_connection(connection)
    except psycopg.Error:
        pool.check()
        raise


# Opened by the app lifespan; every module takes connections from here.
# check_connection drops connections to a primary that has gone away (failover).
pool = ConnectionPool(
    min_size=4, max_size=32, timeout=5, open=False, kwargs={"row_factory": dict_row},
    check=check_connection,
)

SEAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS flight_inventory (
    flight_id text PRIMARY KEY,
    capacity integer NOT NULL,
    seats_sold integer NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS holds (
    hold_id text PRIMARY KEY,
    itinerary_id text NOT NULL,
    passengers integer NOT NULL,
    price_cents integer NOT NULL,
    total_cents integer NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    consumed boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS holds_live ON holds (expires_at) WHERE NOT consumed;
CREATE TABLE IF NOT EXISTS hold_legs (
    hold_id text NOT NULL REFERENCES holds (hold_id) ON DELETE CASCADE,
    flight_id text NOT NULL REFERENCES flight_inventory (flight_id),
    seats integer NOT NULL,
    PRIMARY KEY (hold_id, flight_id)
);
CREATE INDEX IF NOT EXISTS hold_legs_flight ON hold_legs (flight_id);
CREATE TABLE IF NOT EXISTS bookings (
    booking_id text PRIMARY KEY,
    hold_id text NOT NULL UNIQUE REFERENCES holds (hold_id),
    itinerary_id text NOT NULL,
    flight_ids text[] NOT NULL,
    passengers jsonb NOT NULL,
    passenger_count integer NOT NULL,
    total_cents integer NOT NULL,
    status text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    cancelled_at timestamptz
);
CREATE INDEX IF NOT EXISTS bookings_created ON bookings (created_at, booking_id);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key text PRIMARY KEY,
    body_hash text NOT NULL,
    status_code integer,
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
"""


def reset_seat_state(connection):
    """Delete every hold, booking and idempotency key and return all seats."""
    connection.execute("TRUNCATE idempotency_keys, bookings, hold_legs, holds")
    connection.execute("UPDATE flight_inventory SET seats_sold = 0 WHERE seats_sold <> 0")


def copy_csv(connection, table, path):
    with connection.cursor() as cursor:
        with cursor.copy(f"COPY {table} FROM STDIN WITH (FORMAT csv, HEADER true)") as copy:
            with path.open("rb") as source:
                while chunk := source.read(1 << 20):
                    copy.write(chunk)


def flight_catalog_paths():
    return [CATALOG_DIR / "flights.csv", *sorted(CATALOG_DIR.glob("flights-[0-9][0-9][0-9][0-9].csv"))]
