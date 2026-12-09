import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import timezone

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StrictStr, conint

from catalog_store import catalog_pools
from db import pool
from errors import ApiError, error_response

router = APIRouter()

HOLD_SECONDS = 60
MIN_LAYOVER_SECONDS = 45 * 60
MAX_LAYOVER_SECONDS = 240 * 60


class HoldRequest(BaseModel):
    itinerary_id: StrictStr
    passengers: conint(strict=True, ge=1, le=9)


class Passenger(BaseModel):
    name: StrictStr


class BookingRequest(BaseModel):
    hold_id: StrictStr
    passengers: list[Passenger]
    payment_token: StrictStr
    idempotency_key: StrictStr


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lock_inventory(connection, flight_ids):
    """Lock every leg's inventory in the same order across writers."""
    rows = connection.execute(
        "SELECT flight_id, capacity, seats_sold FROM flight_inventory WHERE flight_id = ANY(%s) "
        "ORDER BY flight_id FOR UPDATE",
        (flight_ids,),
    ).fetchall()
    if len(rows) != len(flight_ids):
        raise ApiError(503, "inventory_unavailable", "Catalog and inventory do not match")
    return rows


def held_by_flight(connection, flight_ids):
    """Seats in unexpired, unconsumed holds. Run after the flight locks, in a fresh statement."""
    rows = connection.execute(
        "SELECT l.flight_id, SUM(l.seats)::integer AS held FROM hold_legs l "
        "JOIN holds h USING (hold_id) "
        "WHERE l.flight_id = ANY(%s) AND NOT h.consumed AND h.expires_at > clock_timestamp() "
        "GROUP BY l.flight_id",
        (list(flight_ids),),
    ).fetchall()
    return {row["flight_id"]: row["held"] for row in rows}


def check_connection(legs):
    if len(legs) == 1:
        return
    first, second = legs
    layover = (second["scheduled_departure"] - first["scheduled_arrival"]).total_seconds()
    if first["destination"] != second["origin"]:
        raise ApiError(422, "invalid_itinerary", "second flight does not leave where the first lands")
    if second["destination"] == first["origin"]:
        raise ApiError(422, "invalid_itinerary", "itinerary returns to its origin")
    if not MIN_LAYOVER_SECONDS <= layover <= MAX_LAYOVER_SECONDS:
        raise ApiError(422, "invalid_itinerary", "connection must be 45 to 240 minutes")


@router.post("/holds", status_code=201)
def create_hold(request: HoldRequest):
    flight_ids = request.itinerary_id.split("+")
    if len(flight_ids) > 2:
        raise ApiError(422, "invalid_itinerary", "an itinerary has at most two flights")
    if len(set(flight_ids)) != len(flight_ids):
        raise ApiError(422, "invalid_itinerary", "a flight appears twice")
    found = {}
    for catalog_pool in catalog_pools:
        with catalog_pool.connection() as connection:
            rows = connection.execute(
                "SELECT flight_id, origin, destination, scheduled_departure, scheduled_arrival, base_fare_cents "
                "FROM flights WHERE flight_id = ANY(%s)", (flight_ids,)
            ).fetchall()
        found.update((row["flight_id"], row) for row in rows)
    for flight_id in flight_ids:
        if flight_id not in found:
            raise ApiError(404, "not_found", f"unknown flight {flight_id}")
    legs = [found[flight_id] for flight_id in flight_ids]
    check_connection(legs)
    price = sum(leg["base_fare_cents"] for leg in legs)
    total = price * request.passengers

    hold_id = "h_" + secrets.token_hex(8)
    with pool.connection() as connection:
        with connection.transaction():
            inventory = lock_inventory(connection, flight_ids)
            held = held_by_flight(connection, flight_ids)
            for leg in inventory:
                fid = leg["flight_id"]
                available = leg["capacity"] - leg["seats_sold"] - held.get(fid, 0)
                if available < request.passengers:
                    raise ApiError(409, "insufficient_seats", f"flight {fid} lacks seats")
            expires_at = connection.execute(
                "INSERT INTO holds (hold_id, itinerary_id, passengers, price_cents, total_cents, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, "
                "date_trunc('second', clock_timestamp()) + make_interval(secs => %s)) "
                "RETURNING expires_at",
                (hold_id, request.itinerary_id, request.passengers, price, total, HOLD_SECONDS),
            ).fetchone()["expires_at"]
            connection.cursor().executemany(
                "INSERT INTO hold_legs (hold_id, flight_id, seats) VALUES (%s, %s, %s)",
                [(hold_id, fid, request.passengers) for fid in flight_ids],
            )
    return {
        "hold_id": hold_id,
        "itinerary_id": request.itinerary_id,
        "passengers": request.passengers,
        "price_cents": price,
        "total_cents": total,
        "expires_at": iso(expires_at),
    }


def booking_json(row):
    return {
        "booking_id": row["booking_id"],
        "status": row["status"],
        "itinerary_id": row["itinerary_id"],
        "flight_ids": row["flight_ids"],
        "passengers": row["passengers"],
        "total_cents": row["total_cents"],
        "created_at": iso(row["created_at"]),
    }


def body_hash(request: BookingRequest):
    canonical = json.dumps(request.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@contextmanager
def booking_transaction(connection):
    # PostgreSQL can complete COMMIT with a warning when an administrator interrupts the standby wait.
    interrupted = False

    def observe_notice(notice):
        nonlocal interrupted
        if notice.severity_nonlocalized == "WARNING" and notice.source_function == "SyncRepWaitForLSN":
            interrupted = True

    connection.add_notice_handler(observe_notice)
    try:
        with connection.transaction():
            yield
        if interrupted:
            raise ApiError(503, "booking_outcome_unknown", "Retry with the same idempotency key")
    finally:
        connection.remove_notice_handler(observe_notice)


@router.post("/bookings")
def create_booking(request: BookingRequest):
    digest = body_hash(request)
    with pool.connection() as connection:
        with booking_transaction(connection):
            # Insert first: a concurrent copy of this key blocks on the unique index until
            # this transaction commits, then reads the stored answer.
            inserted = connection.execute(
                "INSERT INTO idempotency_keys (idempotency_key, body_hash) VALUES (%s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1",
                (request.idempotency_key, digest),
            ).fetchone()
            if inserted is None:
                previous = connection.execute(
                    "SELECT body_hash, status_code, response FROM idempotency_keys "
                    "WHERE idempotency_key = %s",
                    (request.idempotency_key,),
                ).fetchone()
                if previous["body_hash"] != digest:
                    raise ApiError(422, "idempotency_conflict", "key was used with a different body")
                # A write makes this commit wait for the synchronous standby, so the
                # stored answer is replicated before it is replayed.
                connection.execute(
                    "UPDATE idempotency_keys SET created_at = created_at WHERE idempotency_key = %s",
                    (request.idempotency_key,),
                )
                return JSONResponse(previous["response"], status_code=previous["status_code"])

            status_code, body = place_booking(connection, request)
            connection.execute(
                "UPDATE idempotency_keys SET status_code = %s, response = %s "
                "WHERE idempotency_key = %s",
                (status_code, Jsonb(body), request.idempotency_key),
            )
    return JSONResponse(body, status_code=status_code)


def place_booking(connection, request):
    """Return (status, body). Raises ApiError to roll back without storing the answer."""
    hold = connection.execute(
        "SELECT hold_id, itinerary_id, passengers, total_cents, consumed, "
        "expires_at > clock_timestamp() AS live FROM holds WHERE hold_id = %s FOR UPDATE",
        (request.hold_id,),
    ).fetchone()
    if hold is None or hold["consumed"] or not hold["live"]:
        return 410, {"error": "hold_gone", "detail": "hold is expired, unknown or already booked"}
    if len(request.passengers) != hold["passengers"]:
        raise ApiError(422, "passenger_mismatch", "passenger count differs from the hold")
    if not request.payment_token.startswith(("tok_ok_", "tok_decline_")):
        raise ApiError(422, "invalid_payment_token", "payment token is not tok_ok_* or tok_decline_*")

    flight_ids = hold["itinerary_id"].split("+")
    lock_inventory(connection, flight_ids)
    live = connection.execute(
        "SELECT expires_at > clock_timestamp() AS live FROM holds WHERE hold_id = %s", (hold["hold_id"],)
    ).fetchone()["live"]
    if not live:
        return 410, {"error": "hold_gone", "detail": "hold is expired, unknown or already booked"}
    if request.payment_token.startswith("tok_decline_"):
        connection.execute("UPDATE holds SET consumed = true WHERE hold_id = %s", (hold["hold_id"],))
        return 402, {"error": "payment_declined", "detail": "payment token was declined"}

    connection.execute("UPDATE holds SET consumed = true WHERE hold_id = %s", (hold["hold_id"],))
    connection.execute(
        "UPDATE flight_inventory SET seats_sold = seats_sold + %s WHERE flight_id = ANY(%s)",
        (hold["passengers"], flight_ids),
    )
    row = connection.execute(
        "INSERT INTO bookings (booking_id, hold_id, itinerary_id, flight_ids, passengers, "
        "passenger_count, total_cents, status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'confirmed') "
        "RETURNING *",
        (
            "b_" + secrets.token_hex(8),
            hold["hold_id"],
            hold["itinerary_id"],
            flight_ids,
            Jsonb([p.model_dump() for p in request.passengers]),
            hold["passengers"],
            hold["total_cents"],
        ),
    ).fetchone()
    return 201, booking_json(row)


@router.get("/bookings/{booking_id}")
def get_booking(booking_id: str):
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT * FROM bookings WHERE booking_id = %s", (booking_id,)
        ).fetchone()
    if row is None:
        return error_response(404, "not_found", "unknown booking")
    return booking_json(row)


@router.delete("/bookings/{booking_id}")
def cancel_booking(booking_id: str):
    with pool.connection() as connection:
        with connection.transaction():
            row = connection.execute(
                "SELECT * FROM bookings WHERE booking_id = %s FOR UPDATE", (booking_id,)
            ).fetchone()
            if row is None:
                return error_response(404, "not_found", "unknown booking")
            if row["status"] == "confirmed":
                lock_inventory(connection, row["flight_ids"])
                connection.execute(
                    "UPDATE flight_inventory SET seats_sold = seats_sold - %s WHERE flight_id = ANY(%s)",
                    (row["passenger_count"], row["flight_ids"]),
                )
                row = connection.execute(
                    "UPDATE bookings SET status = 'cancelled', cancelled_at = clock_timestamp() "
                    "WHERE booking_id = %s RETURNING *",
                    (booking_id,),
                ).fetchone()
    return booking_json(row)
