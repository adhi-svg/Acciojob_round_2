# TomatoX Real-Time Food Delivery Dispatch

TomatoX is a real-time food delivery dispatch platform built with FastAPI, React, PostgreSQL, Redis, and Celery. It implements idempotent order creation, HMAC-verified payment webhooks, transactional outbox dispatch, Redis GEO rider discovery, expiring capacity-reserving rider offers, Server-Sent Events (SSE) tracking, and grounded order-support responses.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full system design, Mermaid diagrams, data model, concurrency guarantees, and trade-offs.

## Technology stack

- **Backend API:** Python 3.12, FastAPI 0.115.12, Uvicorn 0.34.2, Pydantic 2.11.5, SQLAlchemy 2.0.41, Alembic 1.16.1
- **Authentication & security:** JWT (`python-jose[cryptography]`), `bcrypt`, HMAC-SHA256 payment webhooks
- **Relational database:** PostgreSQL 16 (`psycopg[binary]`) for production/Compose; SQLite fallback (`sqlite:///./tomatox.db`) for local dev/unit tests
- **Geospatial & streaming store:** Redis 7 (`redis` 6.2.0) using GEO sets, hashes, sorted sets, and Streams (`GEOSEARCH`, `XADD`, `XREAD`)
- **Background jobs:** Celery 5.5.3 (worker + beat scheduler) with Redis broker/result backend
- **Frontend:** React 19, Vite 6, React Router 7, Axios, Leaflet / React-Leaflet, Tailwind CSS 3
- **Testing & CI:** Pytest 8.3.5, `pytest-asyncio`, `httpx`, GitHub Actions (`.github/workflows/test.yml`)

## Main features and current implementation status

| Area | Backend API | Frontend UI |
|---|---|---|
| Authentication & RBAC | Implemented (`customer`, `restaurant`, `rider`, `admin`; gated admin bootstrap) | Admin sign-in and sign-out on `/` only; no login UI for customer, restaurant, or rider |
| Admin dashboard & live map | Implemented (`/api/admin/stats`, `/api/riders/live`) | Implemented on `/` and `/dispatch` (Leaflet map + OpenStreetMap tiles + rider/restaurant popups) |
| Orders & idempotency | Implemented (`POST /api/orders`, `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/status`) | `/orders` displays orders for `actors.customers[0]` only; no order creation form, no `payment_status` column, and no admin all-orders view |
| Payment webhook verification | Implemented (HMAC-SHA256, ±300s timestamp window, replay protection, amount validation) | No payment UI (webhook endpoint only) |
| Restaurant workflow | Implemented (list incoming orders, `ACCEPTED` after payment, `READY` triggers outbox) | No restaurant UI controls to accept or mark orders `READY` |
| Rider offers & dispatch | Implemented (Celery outbox dispatch, capacity reservation, reject/expire fallback, GPS updates, pickup/delivery) | `/rider` shows the first 12 eval riders with pending offer list, Accept, and Reject buttons; no GPS update or pickup/delivery controls |
| Live tracking (SSE) | Implemented (`GET /api/orders/{id}/track` via Redis Streams) | Implemented on `/tracking` |
| Grounded support | Implemented (`POST /api/support/ask` with DB/Redis/ETA helpers) | No support UI panel |
| Evaluation actors | Implemented (`POST /api/eval/actors`, disabled by default and blocked in production) | **Create Evaluation Actors** button in sidebar |

## Architecture overview

- **FastAPI** serves authentication, orders, payments, riders, tracking (SSE), support, admin metrics, health checks, and optional eval actor endpoints.
- **PostgreSQL** (or local SQLite in dev/unit tests) stores users, profiles, orders, items, payments, payment events, rider offers, assignments, order events, and the transactional `dispatch_outbox`.
- **Redis** stores rider GEO coordinates (`tomatox:riders:geo`), latest location hashes (`tomatox:rider:{rider_id}`), last-seen timestamps (`tomatox:riders:last_seen`), and per-order tracking streams (`tomatox:tracking:{order_id}`). Redis 6.2+ is required for `GEOSEARCH`; use Redis 7.
- **Celery worker & beat** poll `dispatch_outbox` every 2 seconds and expire stale `PENDING` offers every 5 seconds, locking `Rider` → `Order` → `RiderOffer` to prevent duplicate assignments and capacity violations.
- **React/Vite frontend** calls `/api/*` via Vite dev proxy (`http://localhost:8000`) in development or Nginx proxy (`http://api:8000`) in Compose.

## Prerequisites

- **Docker Compose setup:** Docker Engine with Compose v2.
- **Local setup without Docker:** Python 3.12+, Node.js 22+ (with npm), Redis 7 (6.2+ required for `GEOSEARCH`), and PostgreSQL 16 (or SQLite for lightweight local runs).

## Environment configuration (`.env.example`)

Copy `.env.example` to `.env` before running locally or with Compose:

```powershell
Copy-Item .env.example .env
```

Replace placeholder values in `.env` with local-only values (URL-encode special characters in PostgreSQL passwords inside `DATABASE_URL`). Never commit `.env` or real secrets.

| Variable | Purpose |
|---|---|
| `APP_NAME` | Application name (`TomatoX`) |
| `ENVIRONMENT` | `development` or `production` (production enforces strict startup validation) |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | PostgreSQL container database credentials |
| `DATABASE_URL` | SQLAlchemy connection URL (`postgresql+psycopg://...` in production; defaults to `sqlite:///./tomatox.db` if unset) |
| `REDIS_URL` | Redis URL for GEO, location hashes, last-seen index, and tracking streams |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Redis URLs for Celery transport and results (typically DB `/1` and `/2`) |
| `JWT_SECRET_KEY` | JWT signing secret (must be ≥32 chars and non-placeholder in production) |
| `JWT_ALGORITHM` | JWT algorithm (`HS256`) |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | Token lifetime in minutes (`1440` default) |
| `WEBHOOK_SECRET` | HMAC-SHA256 payment webhook key (must be ≥32 chars, non-placeholder, and distinct from `JWT_SECRET_KEY` in production) |
| `ENABLE_EVAL_ACTORS` | Enables `POST /api/eval/actors` outside production; keep `false` normally |
| `ENABLE_ADMIN_REGISTRATION` | Enables non-production admin bootstrap; keep `false` normally |
| `ADMIN_REGISTRATION_TOKEN` | Required `X-Admin-Registration-Token` header when `ENABLE_ADMIN_REGISTRATION=true` |
| `CORS_ORIGINS` | Comma-separated allowed browser origins (no `*` in production) |
| `OFFER_TTL_SECONDS` | Rider offer expiry TTL (`30` default) |
| `RIDER_OFFLINE_SECONDS` | Seconds since last GPS ping before a rider is treated as offline (`60` default) |

## Local setup instructions

### Option A: Local setup without Docker (Windows / PowerShell)

1. Start Redis 7 on `127.0.0.1:6379` (and PostgreSQL if using Postgres instead of SQLite).
2. Configure environment variables (via `.env` or current shell).
3. Start the FastAPI backend:

   ```powershell
   cd backend
   python -m pip install -r requirements.txt
   python -m alembic upgrade head
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

4. Start the Celery worker in a second terminal (inside `backend`):

   ```powershell
   celery -A app.workers.celery_app:celery_app worker --loglevel=info --pool=solo
   ```

5. Start Celery beat in a third terminal (inside `backend`, separate on Windows):

   ```powershell
   celery -A app.workers.celery_app:celery_app beat --loglevel=info
   ```

6. Start the frontend in a fourth terminal:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

Local service URLs:
- Frontend: `http://localhost:5173`
- API & OpenAPI docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

Note: On this development machine, the local Windows PostgreSQL 16 listener runs on `127.0.0.1:55432` and Redis 7.4.6 runs on `127.0.0.1:6379`.

### Option B: Docker Compose

```powershell
docker compose up --build
```

> **Note:** Check the deployment blockers in the final section / `backend/Dockerfile` (`requirements.txt` must be copied before `RUN pip install` for clean Docker builds). Also apply migrations (`python -m alembic upgrade head`) against the Compose PostgreSQL database.

## Test login credentials (development only)

No default admin account or password is hardcoded in the repository.

- **Customer (created by `POST /api/eval/actors` when `ENABLE_EVAL_ACTORS=true`):**
  - Email: `customer_001@eval.local`
  - Password: `EvalPass123`
- **Restaurant (created by `POST /api/eval/actors` when `ENABLE_EVAL_ACTORS=true`):**
  - Email: `restaurant_001@eval.local`
  - Password: `EvalPass123`
- **Rider (created by `POST /api/eval/actors` when `ENABLE_EVAL_ACTORS=true`):**
  - Email: `rider_001@eval.local`
  - Password: `EvalPass123`
- **Admin (bootstrap only, non-production):**
  - Set `ENABLE_ADMIN_REGISTRATION=true` and `ADMIN_REGISTRATION_TOKEN=<your-local-token>`, then register via `POST /api/auth/register` with `"role": "admin"` and header `X-Admin-Registration-Token: <your-local-token>`.
  - Use your registered `<admin-email>` and `<admin-password>` on the Dashboard sign-in form. (Admin registration is always rejected when `ENVIRONMENT=production`.)

## API endpoints

All `/api/*` endpoints except `/api/auth/register`, `/api/auth/login`, `/api/payments/webhook`, and `/api/eval/actors` require `Authorization: Bearer <access_token>`.

| Method | Path | Auth / Role | Summary |
|---|---|---|---|
| `GET` | `/health` | Public | Checks database (`SELECT 1`), Redis (`PING`, `GEOSEARCH`, `XADD`/`DELETE`), and Celery worker ping |
| `POST` | `/api/auth/register` | Public (`admin` requires bootstrap flag + header) | Registers a user (`customer`, `restaurant`, `rider`, or `admin`) and returns JWT |
| `POST` | `/api/auth/login` | Public | Authenticates email/password and returns JWT |
| `GET` | `/api/admin/stats` | `admin` | Returns total/active/completed orders, available/busy riders, pending active assignments |
| `GET` | `/api/orders` | `customer`, `restaurant`, `admin` | Lists orders scoped to the caller's role (up to 500, newest first) |
| `POST` | `/api/orders` | `customer` | Creates order (`restaurant_id`, `items`, `delivery_lat`, `delivery_lng`); optional `Idempotency-Key` |
| `GET` | `/api/orders/{order_id}` | Owning customer/restaurant, assigned rider, or `admin` | Returns order, payment status/amount, assigned rider, and item details |
| `POST` | `/api/orders/{order_id}/status` | Owning restaurant, assigned rider, or `admin` | Transitions order status (`PLACED` → `ACCEPTED` → `READY` → `PICKED_UP` → `DELIVERED`, or `CANCELLED`); invalid transitions return `409` |
| `GET` | `/api/orders/{order_id}/track` | Owning customer/restaurant, assigned rider, or `admin` | Streams Redis-backed `text/event-stream` (SSE) order/payment/dispatch/location events |
| `POST` | `/api/payments/webhook` | HMAC signature (`X-Signature: t=<ts>,v1=<hex>`) | Verifies raw body HMAC-SHA256 using `WEBHOOK_SECRET`, enforces ±300s timestamp window and `PaymentEvent` replay protection |
| `GET` | `/api/riders/live` | `admin` | Returns riders with Redis coordinates/availability and restaurants for the dispatch map |
| `POST` | `/api/riders/{rider_id}/location` | That rider | Updates rider position in Redis GEO, hash, and last-seen sorted set; emits SSE `rider_location` for active assignments |
| `GET` | `/api/riders/{rider_id}/offers` | That rider | Expires stale pending offers for the rider and returns active `PENDING` offers |
| `POST` | `/api/riders/{rider_id}/offers/{offer_id}/accept` | That offer's rider | Atomically accepts a valid non-expired offer if online, within capacity, and order unassigned |
| `POST` | `/api/riders/{rider_id}/offers/{offer_id}/reject` | That offer's rider | Marks a pending offer `REJECTED` and resets the outbox row for fallback dispatch |
| `POST` | `/api/support/ask` | Owning customer/restaurant, assigned rider, or `admin` | Returns grounded answer from DB order status, events, delay classification, Redis rider location, and straight-line ETA |
| `POST` | `/api/eval/actors` | Public (requires `ENABLE_EVAL_ACTORS=true`, non-production) | Seeds real DB actors and Redis GEO locations for local testing |

### Support module helper functions (`backend/app/api/support.py`)

- `get_order_status(db, order_id)`
- `get_rider_location(rider_id)`
- `get_order_events(db, order_id)`
- `calculate_order_delay(db, order_id)`
- Distance/ETA helpers in `backend/app/services/eta.py`: `haversine_km`, `estimate_eta`

## Running tests and frontend build

```powershell
# Backend tests (SQLite fixture by default)
cd backend
python -m pytest -q

# Include PostgreSQL constraint/concurrency tests (use a disposable DB only)
$env:TOMATOX_POSTGRES_URL="postgresql+psycopg://user:password@127.0.0.1:5432/tomatox_test"
python -m pytest -q

# Frontend production build
cd frontend
npm ci
npm run build
```

## Actual test results (verified locally)

- **Backend unit/API suite (`backend/tests/test_api.py` via `python -m pytest -q`):** **15 passed, 0 failed** (SQLite isolated fixture).
  - Covers auth/RBAC, admin bootstrap gating, production settings validation, order idempotency & payment gating, illegal transitions, HMAC signature/replay/amount checks, eval actor contracts & Redis failure handling, coordinate validation, expired offer rejection, live dispatch admin guard, and `/health` Redis GEO probe.
- **PostgreSQL integration tests (`backend/tests/test_postgres_constraints.py`):** **3 skipped** (unverified in this run because `TOMATOX_POSTGRES_URL` was not set).
  - `test_rider_capacity_and_assignment_constraints`
  - `test_concurrent_assignment_has_one_winner`
  - `test_concurrent_capacity_reservation_has_one_winner`
- **Frontend build (`npm run build`):** **Passed** (`vite build` succeeded cleanly).
- **Live end-to-end verification (local SQLite + Redis 7.4.6 + Celery worker/beat + FastAPI + Vite):** **Passed**
  - `/health` returned `{"status":"ok","service":"TomatoX","database":"ok","redis":"ok","celery":"ok"}`.
  - Full lifecycle verified: order creation → idempotency → HMAC webhook & replay → restaurant `ACCEPTED` / `READY` → Celery dispatch → rider reject & fallback → rider accept → GPS update → `PICKED_UP` → `DELIVERED` → SSE tracking events (`payment_status`, `offer_created`, `assignment`, `rider_location`, `order_status`) → grounded `/api/support/ask`.
  - Restrictions verified: cross-customer `403`, unassigned rider `403`, pre-payment accept `409`, invalid transitions `409`, duplicate accept `409`, capacity=1 enforcement, and expired offer `410` (plus automatic Celery beat expiry & rotation across multiple riders).
- **Headless Chrome UI verification (`http://localhost:5173`):** **Passed** for implemented screens (`/`, `/dispatch`, `/orders`, `/rider`, `/tracking`) with `0` console errors and `0` JS exceptions (only `404 /favicon.ico`). Confirmed non-admin login rejection, admin login/logout, Create Evaluation Actors (`100` riders, `10` restaurants, `20` customers), Leaflet map with `112` markers & popup, Orders table (`customer_001` orders), Rider console Accept click persisting assignment in DB, and live SSE event rendering on `/tracking`.
- **Load simulator (`scripts/simulator.py`):** **Unverified** in this run (not executed against PostgreSQL).

## AI usage log

- **Development & hardening:** AI coding assistants (GitHub Copilot, noted in commit `bc14913`, and Antigravity) were used to assist with repository review, hardening checks, documentation (`README.md`, `ARCHITECTURE.md`), and diagnosing/fixing bugs found during live verification.
- **Bug found and fixed via live verification:** In `backend/app/api/support.py`, `calculate_order_delay()` raised a `500 Internal Server Error` on SQLite (`TypeError: can't subtract offset-naive and offset-aware datetimes`) and `get_rider_location()` omitted `"speed"` (causing ETA to always fall back to `25` km/h). Adding `_as_utc()` and returning `"speed"` resolved both; re-tested live (`200 OK`) and via `python -m pytest -q` (`15 passed, 3 skipped`).
- **Verification discipline:** All test counts, route tables, and UI limitations reported above reflect actual executed checks; PostgreSQL concurrency tests and the load simulator are explicitly marked unverified/skipped where not executed.

## Known deployment notes

- Do not use `docker-compose.yml` directly as a production deployment without managed PostgreSQL/Redis, TLS, unique strong secrets, restricted CORS, protected API docs, backups, monitoring, and fixing the `backend/Dockerfile` `COPY` order (`requirements.txt` before `pip install`).
- Admin registration and eval actor creation are disabled by default and rejected when `ENVIRONMENT=production`.
