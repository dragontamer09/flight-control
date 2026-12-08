# Project 3 catalog and booking database design

Store the flight schedule on two PostgreSQL catalog nodes, routed by departure airport. Keep the seat inventory for every flight, along with holds, bookings and idempotency records, in one booking database with a synchronous standby. The application will query the catalog nodes for schedule candidates and the booking primary for availability. This moves the search work currently done by the CSV indexes in `search.py` into PostgreSQL while keeping every itinerary write in one transaction. [Issue #29](https://github.com/dragontamer09/flight-control/issues/29)

## Catalog partitioning

Use application-routed list partitioning on `flights.origin`. Each node has its own `flights` table, and the loader and search code use the same fixed airport-to-node map for every catalog year.

| Node | Departure airports | 2027 rows | 2028 rows |
| --- | --- | ---: | ---: |
| A | ATL, DFW, LAS, LAX, MSP, ORD, PDX | 87,612 | 87,780 |
| B | BOI, BOS, DEN, JFK, PHX, SEA, SFO, SLC | 87,612 | 87,780 |
| Total | All 15 airports | 175,224 | 175,560 |

Every first-leg search already specifies an origin and local departure date, so the application sends that lookup to exactly one node. Tests 2, 4 and 5 concentrate requests on one travel date. Splitting by origin lets both catalog nodes serve first-leg requests even on those days. The map splits the rows evenly and assigns about 50% of the grader's weighted first-leg demand to each node. That estimate sums the weights of the eligible origin–destination pairs in `workload.py` by origin. Connection traffic adds a separate load on each node. [Flight Control contract](../CONTRACT.md#tests)

Keep `flight_id` as the primary key on each node. Add B-tree indexes on `(origin, origin_local_date)` for first legs and `(origin, destination, scheduled_departure)` for the second-leg route and UTC time range. [PostgreSQL multicolumn indexes](https://www.postgresql.org/docs/17/indexes-multicolumn.html)

## Table ownership and loading

| Database | Tables and ownership |
| --- | --- |
| Catalog A and B | `airports` contains the full 15-airport reference set on each node. `flights` contains that node's schedule rows, including the published capacity and fare. Catalog tables are read-only during a run. |
| Booking primary and synchronous standby | `flight_inventory(flight_id, capacity, seats_sold)` holds one row per flight. `holds`, `hold_legs`, `bookings` and `idempotency_keys` stay together. `hold_legs.flight_id` references local `flight_inventory`. |

Load the 2027 and 2028 schedules into the catalog nodes and seed booking inventory IDs and capacities from the same input. Validate before serving traffic that the catalog flight IDs are disjoint across the nodes, their union matches the input, and booking inventory has exactly those IDs and capacities. The booking database is authoritative for availability. [Catalog loading issue #28](https://github.com/dragontamer09/flight-control/issues/28) · [Catalog implementation issue #30](https://github.com/dragontamer09/flight-control/issues/30)

## Nonstop and connecting search

1. Query the node for the requested origin with `origin = requested_origin` and `origin_local_date = requested_date`. Keep the flights that arrive at the requested destination as nonstop candidates.
2. For each other first leg, route the second-leg lookup by the airport where it lands. Group the lookups by owning node and send one batch per needed node. Each lookup matches the connection airport as origin, the requested destination, and departures from 45 through 240 minutes after the first arrival, inclusive. Use UTC timestamps for this range and exclude returns to the original airport.
3. Assemble itineraries with their legs in travel order, deduplicate candidate flight IDs and fetch availability in one query on the booking primary. Use the minimum availability across the legs. Filter by party size before applying the existing nonstop-first ordering and the 20-result cap. Preserve every available nonstop and the contract's minimum result count.

For example, a December 31, 2027 search from LAX to ATL can use `FC361-20271231` from LAX to JFK on A, then `FC244-20280101` from JFK to ATL on B. The layover is 125 minutes. The second lookup uses the arrival-based range and can find this flight on January 1. If a required node or the booking database is unavailable, return a service error so an outage cannot appear as an empty or incomplete search. [Itinerary and search rules](../CONTRACT.md#itineraries)

## Atomic holds, bookings and cancellations

**Hold.** The contract allows a client to submit flight IDs directly. Fetch the referenced schedule rows by `flight_id` in one batch per catalog node, validate the route and layover, and compute the price before opening the booking transaction. Return `404` for an unknown flight once the catalog lookups have succeeded, or a service error if the lookup cannot be completed. In a `READ COMMITTED` transaction, lock the inventory rows for all legs in ascending `flight_id` order with `SELECT ... FOR UPDATE`. In a fresh statement, count unconsumed holds that have yet to expire. For every leg, check `capacity - seats_sold - seats_held` against the party size. Insert the 60-second hold and every hold leg together, or roll the transaction back and return `409` when any leg lacks seats. [PostgreSQL Read Committed behavior](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED)

**Booking.** Claim the idempotency key and lock the hold. Lock all its inventory rows in the same order and check that the hold is still live using database time after the locks are acquired. A valid booking consumes the hold, increments each leg's sold count, and stores the booking and the idempotent response in one transaction. A declined payment consumes the hold and releases all held seats in the same transaction that records the decline. A matching retry returns the stored answer, and a changed request body with the same key returns `422`. Booking uses the recorded hold legs and price, so it needs only the booking primary.

**Cancellation and audit.** Lock the booking and its inventory rows, release all sold seats and mark it cancelled in one transaction. A repeat cancellation returns the cancelled booking without releasing seats again. `/admin/flights/{flight_id}` reads inventory and active holds, while `/admin/stats` and `/admin/bookings` read booking data. `/admin/reset` clears holds, bookings, idempotency keys and sold counts in one booking transaction. [Seat and audit rules](../CONTRACT.md#seats)

Both legs always share one write transaction even when their schedules live on different nodes. The inventory locks serialize competing reservations and the transaction commits every leg together. Set `synchronous_commit = on` with one named synchronous standby so a commit waits for the standby to flush its write-ahead log (WAL). Send confirmation only after synchronous commit succeeds. Treat a connection failure or a warning that the replication wait was interrupted as an unknown outcome and allow the client to retry with the same key. In synchronous mode, commit a WAL-logged update to the key before replaying a stored confirmation. That flush also covers the earlier booking if it had committed locally before an interrupted replication wait. Failover uses one writable primary at a time. [PostgreSQL WAL settings](https://www.postgresql.org/docs/17/runtime-config-wal.html#GUC-SYNCHRONOUS-COMMIT) · [PostgreSQL replication wait behavior](https://github.com/postgres/postgres/blob/REL_17_STABLE/src/backend/replication/syncrep.c) · [Replication issue #32](https://github.com/dragontamer09/flight-control/issues/32) · [Failover issue #33](https://github.com/dragontamer09/flight-control/issues/33)

## One-node comparison

Route all 15 airports to one PostgreSQL catalog node, with all 350,784 flights, the same schema and indexes, and the same two-stage search and availability lookup. Keep the booking primary and its standby, app version, machine, seed, query mix and concurrency fixed across both configurations. Run each configuration repeatedly with the same warm-up and record throughput, p50 and p95 latency, resource allocations and per-node row counts.

Capture `EXPLAIN (ANALYZE, BUFFERS)` for the first-leg and second-leg queries on the nodes that receive them. Record which nodes the app called for a single-node route and a cross-node connection. The plans show local index and buffer usage, while the routing record shows how the app chose the nodes. Compare the measurements to see whether smaller indexes and split read load outweigh the extra round trips for cross-node searches. [Search comparison issue #31](https://github.com/dragontamer09/flight-control/issues/31)
