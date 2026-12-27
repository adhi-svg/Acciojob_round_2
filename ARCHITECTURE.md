# TomatoX Architecture

This document describes the **actual implemented architecture** of TomatoX based on the current codebase. Features that exist only as backend endpoints (or are not implemented in the frontend UI) are explicitly noted.

## 1. High-level system architecture

```mermaid
flowchart LR
    Browser["React / Vite Frontend<br/>(Dashboard, Dispatch Map, Orders, Rider, Tracking)"]
    Proxy["Dev Vite Proxy / Nginx<br/>(/api/* -> FastAPI)"]
    API["FastAPI Backend<br/>(app/main.py + routers)"]
    PG[("PostgreSQL 16<br/>(SQLite fallback in local dev/tests)")]
    Redis[("Redis 7<br/>GEO, Hashes, ZSET, Streams,<br/>Celery Broker/Backend")]
    Worker["Celery Worker<br/>(dispatch_pending, dispatch_order, expire_offers)"]
    Beat["Celery Beat<br/>(2s outbox poll, 5s expiry sweep)"]
    Pay["Payment Webhook Sender<br/>(HMAC-SHA256 signed POST)"]

    Browser -->|"HTTP JSON & SSE"| Proxy --> API
    Pay -->|"POST /api/payments/webhook"| API
    API -->|"SQLAlchemy ORM + row locks"| PG
    API -->|"GEO / HSET / ZADD / XADD / XREAD"| Redis
    Beat -->|"schedule"| Redis
    Redis -->|"broker DB 1"| Worker
    Worker -->|"results DB 2"| Redis
    Worker -->|"SQLAlchemy + FOR UPDATE"| PG
    Worker -->|"GEOSEARCH / ZSCORE / XADD"| Redis
```

### Component interactions
- **Frontend (`frontend/src/main.jsx`):** Uses Axios for REST calls and `fetch` streaming (`ReadableStream`) for SSE tracking on `/tracking`. Maps render OpenStreetMap tiles with `react-leaflet` on `/dispatch`. No customer order creation form, restaurant action panel, or rider GPS/status controls exist in the UI yet.
- **FastAPI (`backend/app/main.py`):** Exposes REST routers (`auth`, `orders`, `payments`, `riders`, `support`, `tracking`, `eval`), `/api/admin/stats`, and `/health`. Startup currently calls `Base.metadata.create_all(bind=engine)` via `@app.on_event("startup")`.
- **PostgreSQL / SQLAlchemy (`backend/app/database.py`, `backend/app/models.py`):** Source of truth for users, profiles, orders, payments, webhook events, offers, assignments, order events, and the transactional outbox. Non-SQLite engines configure `pool_size=20`, `max_overflow=40`, `pool_timeout=30`.
- **Redis 7 (`backend/app/services/redis_service.py`):** Stores:
  - `tomatox:riders:geo` — GEO set of rider coordinates queried with `GEOSEARCH`.
  - `tomatox:rider:{rider_id}` — hash storing `lat`, `lng`, `heading`, `speed`, `last_seen`.
  - `tomatox:riders:last_seen` — sorted set scoring riders by Unix timestamp for online/offline checks.
  - `tomatox:tracking:{order_id}` — Redis Stream (`maxlen=1000`) backing SSE tracking.
  - Celery broker (`/1`) and result backend (`/2`).
- **Celery (`backend/app/workers/celery_app.py`, `dispatch.py`):** Uses JSON serialization, `task_acks_late=True`, `task_reject_on_worker_lost=True`, and `worker_prefetch_multiplier=1`. Beat schedules:
  - `poll-dispatch-outbox` → `dispatch_pending` every `2.0` seconds.
  - `expire-dispatch-offers` → `expire_offers` every `5.0` seconds.

## 2. Main data model and relationships

```mermaid
erDiagram
    USERS ||--o| CUSTOMERS : "id"
    USERS ||--o| RESTAURANTS : "id"
    USERS ||--o| RIDERS : "id"
    CUSTOMERS ||--o{ ORDERS : "customer_id"
    RESTAURANTS ||--o{ ORDERS : "restaurant_id"
    RIDERS ||--o{ ORDERS : "assigned_rider_id"
    ORDERS ||--|{ ORDER_ITEMS : "order_id"
    ORDERS ||--|| PAYMENTS : "order_id (unique)"
    ORDERS ||--o{ PAYMENT_EVENTS : "order_id (nullable, replay id PK)"
    ORDERS ||--o{ RIDER_OFFERS : "order_id"
    RIDERS ||--o{ RIDER_OFFERS : "rider_id"
    ORDERS ||--o| ASSIGNMENTS : "order_id (unique)"
    RIDERS ||--o{ ASSIGNMENTS : "rider_id"
    ORDERS ||--o{ ORDER_EVENTS : "order_id"
    ORDERS ||--o| DISPATCH_OUTBOX : "order_id (unique)"
```

Key constraints in `backend/app/models.py`:
- `riders`: `CHECK (capacity >= 1)`, `CHECK (active_order_count >= 0)`, `CHECK (active_order_count <= capacity)` (added on non-SQLite in Alembic migration `20261224_constraints`).
- `orders`: `UNIQUE (customer_id, idempotency_key)` prevents duplicate order creation for the same customer and idempotency key.
- `payments`: `UNIQUE (order_id)` ensures one payment record per order.
- `payment_events`: `id` primary key provides database-backed webhook event deduplication.
- `rider_offers`: partial unique index `uq_rider_offer_pending` on `(order_id) WHERE status = 'PENDING'` enforces at most one active pending offer per order, while allowing multiple historical terminal rows (`ACCEPTED`, `REJECTED`, `EXPIRED`). Index `ix_rider_pending_reservations` on `(rider_id, status, expires_at)` accelerates capacity checks.
- `assignments`: `UNIQUE (order_id)` and `CHECK (rider_id IS NOT NULL)` guarantee at most one assignment record per order.
- `dispatch_outbox`: `UNIQUE (order_id)` with indexed `published` flag.

## 3. Complete order lifecycle

Allowed transitions are enforced in `backend/app/api/orders.py` (`TRANSITIONS`):

```mermaid
stateDiagram-v2
    [*] --> PLACED : POST /api/orders (customer)
    PLACED --> ACCEPTED : Restaurant / Admin (requires payment_status == SUCCEEDED)
    PLACED --> CANCELLED : Restaurant / Admin
    ACCEPTED --> READY : Restaurant / Admin (inserts dispatch_outbox row)
    ACCEPTED --> CANCELLED : Restaurant / Admin
    READY --> PICKED_UP : Assigned Rider / Admin
    READY --> CANCELLED : Restaurant / Admin
    PICKED_UP --> DELIVERED : Assigned Rider / Admin (releases rider capacity & completes assignment)
    PICKED_UP --> CANCELLED : Restaurant / Admin
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Notes:
- Accepting a `PLACED` order before `payment_status == "SUCCEEDED"` returns `409 Conflict`.
- Illegal state transitions return `409 Conflict`.
- When status becomes `DELIVERED`, the assigned rider's `active_order_count` is decremented (under row lock) and the `ACTIVE` assignment is marked `COMPLETED` with `released_at` set.

## 4. Rider discovery and dispatch flow

```mermaid
sequenceDiagram
    participant R as Restaurant
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Beat as Celery Beat / Worker
    participant Redis as Redis 7
    participant D as Rider

    R->>API: POST /api/orders/{id}/status {status: "READY"}
    API->>DB: Update order=READY + insert OrderEvent + insert Outbox(published=false)
    API->>DB: COMMIT (single transaction)
    API->>Redis: XADD tomatox:tracking:{id} (order_status: READY)
    Beat->>DB: Poll Outbox WHERE published = false (every 2s, limit 500)
    Beat->>Redis: GEOSEARCH tomatox:riders:geo (100 km, ASC, count 100)
    loop For each nearby rider
        Beat->>DB: SELECT Rider FOR UPDATE
        Beat->>Redis: ZSCORE tomatox:riders:last_seen {rider_id}
        Beat->>DB: Check rider.available & not offline
        Beat->>DB: SELECT Order FOR UPDATE
        Beat->>DB: Check no active pending offer & capacity (active + pending < capacity)
        Beat->>DB: Skip riders with prior ACCEPTED/REJECTED/EXPIRED offer for this order
        Beat->>DB: Insert RiderOffer(PENDING, expires_at=now+TTL) + Outbox.published=true
    end
    Beat->>Redis: XADD tomatox:tracking:{id} (offer_created)
    D->>API: GET /api/riders/{rider_id}/offers
    D->>API: POST /api/riders/{rider_id}/offers/{offer_id}/accept
    API->>DB: Lock Rider -> Order -> RiderOffer; validate online, TTL, capacity, unassigned
    API->>DB: Offer=ACCEPTED, Order.assigned_rider_id, Rider.active_order_count+1, Assignment(ACTIVE)
    API->>Redis: XADD tomatox:tracking:{id} (assignment: ASSIGNED)
```

If no eligible rider is found, dispatch emits `{"type": "assignment", "status": "NO_RIDER"}` to the order tracking stream and leaves `Outbox.published = False` so subsequent polling retries.

## 5. Offer expiry, rejection, and fallback behaviour

- **Rejection (`POST /api/riders/{rider_id}/offers/{offer_id}/reject`):** Locks `Rider` → `Order` → `RiderOffer`. If the offer is already past `expires_at`, it is marked `EXPIRED` and returns `410`. Otherwise it is marked `REJECTED` and the order's `Outbox.published` is set back to `False` so Celery re-dispatches to another rider on the next tick.
- **Lazy expiry on read/accept:** `GET /api/riders/{rider_id}/offers` expires overdue `PENDING` offers for that rider and resets their orders' `Outbox.published` flags to `False`. Calling `accept` on an overdue offer marks it `EXPIRED`, resets `Outbox.published = False`, and returns `410 Gone`.
- **Background expiry sweep (`expire_offers`, every 5s):** Selects overdue `PENDING` offers with `with_for_update(skip_locked=True)`, marks them `EXPIRED`, publishes `offer_expired` events, resets affected orders' `Outbox.published = False`, commits, and invokes `dispatch_order(order_id)` immediately for fallback.
- **Preventing immediate re-offers:** `dispatch_order` skips any rider that already has an `ACCEPTED`, `REJECTED`, or `EXPIRED` offer for the same `order_id`. Migration `20261226_offer_attempt_history` removed the old `uq_offer_attempt` constraint on PostgreSQL so repeated historical rows remain allowed.

## 6. Transactional outbox and background processing

- When a restaurant marks an order `READY`, `orders.py` writes both `order.status = "READY"` and a `dispatch_outbox` row (`published=False`) inside **one** database transaction. This ensures the API does not lose dispatch triggers if Redis or Celery is temporarily unavailable at commit time.
- Celery tasks (`dispatch_pending`, `dispatch_order`, `expire_offers`) configure `autoretry_for=(Exception,)`, `retry_backoff=True`, `retry_backoff_max=30`, `retry_jitter=True`, and `max_retries=5`.
- Because `dispatch_outbox` rows stay `published=False` until a valid offer is created or the order is no longer assignable, worker retries and crashes safely resume dispatch without losing orders.

## 7. Concurrency and rider-capacity protection

- **Consistent lock ordering:** Both `dispatch.py` and `riders.py` (`accept_offer`, `reject_offer`) lock rows in the order `Rider` → `Order` → `RiderOffer` using `with_for_update()`, reducing deadlock risk between background dispatch and rider API calls.
- **Pending offer capacity reservation:** Both dispatch and acceptance count active orders plus unexpired `PENDING` offers:
  - Dispatch requires `active_order_count + pending_reservations < rider.capacity`.
  - Acceptance requires `active_order_count + pending_reservations <= rider.capacity` (the offer being accepted is itself included in `pending_reservations`).
- **Database safety nets:** PostgreSQL enforces rider capacity check constraints, unique `assignments.order_id`, and partial unique index `uq_rider_offer_pending`. The SQLite test/dev fallback relies on the application-level checks.
- **Offline detection:** Riders whose `tomatox:riders:last_seen` score is missing or older than `RIDER_OFFLINE_SECONDS` (default `60`s) are marked unavailable and cannot be offered or accept orders until a fresh GPS ping arrives.

## 8. Tracking and SSE flow

- **Write path:** `publish_order_event()` in `backend/app/services/redis_service.py` appends JSON-flat dictionaries to `tomatox:tracking:{order_id}` with `maxlen=1000`. Current event types emitted:
  - `payment_status` (`SUCCEEDED`)
  - `order_status` (`ACCEPTED`, `READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`)
  - `offer_created`, `offer_expired`
  - `assignment` (`ASSIGNED`, `NO_RIDER`)
  - `rider_location` (`rider_id`, `lat`, `lng`, `heading`) — emitted on `POST /api/riders/{id}/location` for every `ACTIVE` assignment of that rider.
- **Read path (`GET /api/orders/{order_id}/track`):** Authorizes via `require_order_access()`, then streams `StreamingResponse(..., media_type="text/event-stream")` reading from `"0-0"` forward with `redis.xread(..., count=20, block=1000)` and `asyncio.sleep(0.5)`. Emits `: keep-alive` comments when idle and `: tracking temporarily unavailable` if Redis raises an error. Response headers include `Cache-Control: no-cache` and `X-Accel-Buffering: no`.
- **Frontend consumption:** `/tracking` uses `fetch` with `Authorization: Bearer <token>` (since native `EventSource` cannot send custom Authorization headers), splits chunks on `\n\n`, parses `data: ` JSON payloads, and displays the latest 20 events.

## 9. Payment webhook verification

Implemented in `backend/app/api/payments.py` (`POST /api/payments/webhook`):
1. Reads the raw request body (`await request.body()`).
2. Parses `X-Signature` formatted as `t=<unix_seconds>,v1=<hex_digest>`.
3. Rejects missing/malformed headers (`401`) and timestamps older/newer than `300` seconds (`401`).
4. Computes `expected = HMAC-SHA256(WEBHOOK_SECRET, f"{timestamp}.".encode() + raw)` and compares with `hmac.compare_digest()`.
5. Deduplicates on `PaymentEvent.id` (primary key): existing events immediately return `{"received": True, "idempotent": True}`.
6. Locks the `Order` row (`with_for_update()`), verifies `abs(amount - order.total) <= 0.001` (`400` on mismatch).
7. Ignores non-`payment.succeeded` event types after recording `PaymentEvent`.
8. For `payment.succeeded`, locks the `Payment` row, updates `payment.status` and `order.payment_status` to `"SUCCEEDED"`, inserts `PaymentEvent`, handles concurrent `IntegrityError` as idempotent, commits, and publishes a `payment_status` tracking event.

## 10. Grounded support endpoint

`POST /api/support/ask` (`backend/app/api/support.py`) authorizes access with `require_order_access()` and constructs responses purely from stored backend data using:
- `get_order_status(db, order_id)` — order status, assigned rider, payment status, created timestamp.
- `get_rider_location(rider_id)` — Redis hash fields (`lat`, `lng`, `heading`, `speed`, `last_seen`), returning `None` if unavailable.
- `get_order_events(db, order_id)` — chronological `OrderEvent` history.
- `calculate_order_delay(db, order_id)` — normalizes naive/aware timestamps via `_as_utc()` and classifies orders aged ≥15 min (`payment_delay`, `restaurant_preparation_delay`, `rider_assignment_delay`, `missing_gps_updates`, or `rider_travel_delay`).
- `haversine_km()` and `estimate_eta()` (`backend/app/services/eta.py`) — straight-line ETA estimate (explicitly flagged as non-traffic) with a 15 km/h floor.

No external LLM API is called by the current implementation.

## 11. Technology choices and important trade-offs

- **Transactional outbox vs. direct enqueue:** Writing `dispatch_outbox` inside the `READY` transaction eliminates lost dispatches on broker hiccups, at the cost of up to ~2 seconds of polling latency (`poll-dispatch-outbox`).
- **Redis GEO + Streams vs. PostGIS / Kafka:** Redis gives sub-millisecond `GEOSEARCH` and simple SSE stream fanout with minimal operational footprint; trade-off is in-memory durability (mitigated by AOF in Compose) and manual cleanup/maxlen capping (`maxlen=1000`).
- **Celery `--pool=solo`:** Used for Windows compatibility and deterministic local execution; trade-off is single-process task concurrency inside one worker container.
- **SQLite dev fallback vs. PostgreSQL:** Allows quick local API tests without installing Postgres, but SQLite lacks true `FOR UPDATE` row locks and PostgreSQL check constraints (`ck_rider_capacity_limit` is skipped on SQLite). Production validation rejects non-PostgreSQL `DATABASE_URL`.
- **Single-rider sequential offers vs. broadcast:** Offering to the nearest eligible rider one at a time avoids race noise and double-accept UX churn; trade-off is slightly slower assignment when riders reject or ignore offers (bounded by `OFFER_TTL_SECONDS`).
- **Straight-line Haversine ETA vs. routing API:** Deterministic, zero external API cost/keys, and grounded; trade-off is lower real-world accuracy than road-network/traffic routing.
- **JWT + `fetch` SSE vs. cookie `EventSource`:** Keeps auth stateless across API clients and Swagger, at the cost of manual SSE stream parsing on the frontend.
- **Minimal operations UI:** Frontend focuses on admin dashboard, live dispatch map, orders table (customer-scoped), rider offer acceptance/rejection (first 12 eval riders), and SSE tracking; full customer/restaurant/rider self-service forms remain API-only.
