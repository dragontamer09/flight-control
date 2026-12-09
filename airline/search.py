from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Request

from catalog_store import CONNECTION_LEGS_SQL, FIRST_LEGS_SQL, ORIGIN_NODE, catalog_pools
from db import pool
from errors import ApiError
from seats import MAX_LAYOVER_SECONDS, MIN_LAYOVER_SECONDS, iso

router = APIRouter()
MIN_LAYOVER = timedelta(seconds=MIN_LAYOVER_SECONDS)
MAX_LAYOVER = timedelta(seconds=MAX_LAYOVER_SECONDS)


def connection_windows(first_legs, origin, destination):
    windows = defaultdict(list)
    for first in first_legs:
        airport = first["destination"]
        if airport != destination and airport != origin:
            arrival = first["scheduled_arrival"]
            windows[ORIGIN_NODE[airport]].append((first["flight_id"], airport, arrival + MIN_LAYOVER, arrival + MAX_LAYOVER))
    return windows


def search_candidates(origin, destination, day):
    with catalog_pools[ORIGIN_NODE[origin]].connection() as connection:
        first_legs = connection.execute(FIRST_LEGS_SQL, (origin, day)).fetchall()

    candidates = [(first,) for first in first_legs if first["destination"] == destination]
    first_by_id = {leg["flight_id"]: leg for leg in first_legs}
    for node, legs in connection_windows(first_legs, origin, destination).items():
        first_ids, airports, earliest, latest = map(list, zip(*legs))
        with catalog_pools[node].connection() as connection:
            second_legs = connection.execute(
                CONNECTION_LEGS_SQL, (first_ids, airports, earliest, latest, destination)
            ).fetchall()
        candidates.extend((first_by_id[second["first_id"]], second) for second in second_legs)
    return candidates


@router.get("/search")
def search(request: Request):
    params = request.query_params
    origin, destination = params.get("origin", ""), params.get("destination", "")
    try:
        travel_date = params.get("date", "")
        day = date.fromisoformat(travel_date)
        passengers = int(params.get("passengers", ""))
        if origin not in ORIGIN_NODE or destination not in ORIGIN_NODE or day.isoformat() != travel_date:
            raise ValueError
        if not 1 <= passengers <= 9:
            raise ValueError
    except ValueError:
        raise ApiError(422, "invalid_request", "Invalid search parameters")

    candidates = search_candidates(origin, destination, day) if origin != destination else []
    if not candidates:
        return {"itineraries": []}

    ids = list({leg["flight_id"] for itinerary in candidates for leg in itinerary})
    with pool.connection() as connection:
        rows = connection.execute("""
            SELECT f.flight_id, f.capacity - f.seats_sold - COALESCE(SUM(hl.seats) FILTER
                (WHERE h.expires_at > statement_timestamp() AND NOT h.consumed), 0) AS available
            FROM flight_inventory f LEFT JOIN hold_legs hl ON hl.flight_id = f.flight_id
            LEFT JOIN holds h ON h.hold_id = hl.hold_id
            WHERE f.flight_id = ANY(%s) GROUP BY f.flight_id
        """, (ids,)).fetchall()
    available = {row["flight_id"]: row["available"] for row in rows}
    if len(available) != len(ids):
        raise ApiError(503, "inventory_unavailable", "Catalog and inventory do not match")

    results = []
    for itinerary in candidates:
        flight_ids = [leg["flight_id"] for leg in itinerary]
        seats = min(available[flight_id] for flight_id in flight_ids)
        if seats >= passengers:
            results.append({
                "itinerary_id": "+".join(flight_ids), "flight_ids": flight_ids,
                "departure": iso(itinerary[0]["scheduled_departure"]),
                "arrival": iso(itinerary[-1]["scheduled_arrival"]),
                "stops": len(itinerary) - 1, "price_cents": sum(leg["base_fare_cents"] for leg in itinerary),
                "seats_available": seats,
            })
    results.sort(key=lambda item: (item["stops"], item["price_cents"], item["departure"], item["itinerary_id"]))
    return {"itineraries": results[:20]}
