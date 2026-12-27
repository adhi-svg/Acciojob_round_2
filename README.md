# TomatoX Real-Time Food Delivery Dispatch

TomatoX is a FastAPI and React dispatch application using PostgreSQL for transactional state, Redis GEO and Streams for rider locations and tracking, and Celery for asynchronous dispatch.

## Architecture

- FastAPI exposes authentication, order, payment, rider, tracking, support, admin, and evaluation APIs.
- PostgreSQL stores users, orders, payments, offers, assignments, and the transactional dispatch outbox.
- Redis stores rider GEO positions, recent location data, and per-order tracking streams. Redis 6.2+ is required for `GEOSEARCH`; use Redis 7 for the supported setup.
- Celery dispatches eligible riders from the outbox. Rider offers reserve capacity until accepted, rejected, or expired.
- The React/Vite frontend uses the API for dashboard metrics, orders, live rider locations, offers, and SSE tracking.

## Local setup

1. Copy `.env.example` to `.env`.
2. Replace the PostgreSQL password, `JWT_SECRET_KEY`, and `WEBHOOK_SECRET` with local-only values. URL-encode special characters in the PostgreSQL password inside `DATABASE_URL`.
3. Keep `ENABLE_ADMIN_REGISTRATION=false` except during a controlled administrator bootstrap. Keep `ENABLE_EVAL_ACTORS=false` outside local demos/tests.
4. Start the local stack:

   ```powershell
   docker compose up --build
   ```

5. Apply database migrations:

   ```powershell
   cd backend
   python -m alembic upgrade head
   ```

The Compose stack includes PostgreSQL 16, Redis 7 with AOF persistence, FastAPI, Celery worker/beat, and the frontend. Host ports bind to loopback for local development. PostgreSQL and Redis use named volumes. Do not remove those volumes to troubleshoot an existing database.

### Local setup without Docker

Run PostgreSQL and Redis separately, then set their connection URLs in the shell or `.env`. In the backend directory:

```powershell
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Start the worker in another terminal:

```powershell
celery -A app.workers.celery_app:celery_app worker --loglevel=info --pool=solo
```

Run Celery beat separately on Windows:

```powershell
celery -A app.workers.celery_app:celery_app beat --loglevel=info
```

Start the frontend with `cd frontend; npm install; npm run dev`. Vite proxies `/api` to `http://localhost:8000`. The frontend container's Nginx configuration proxies `/api` to the Compose API service.

Services:

- API and OpenAPI: `http://localhost:8000/docs`
- Health: `http://localhost:8000/health` (checks PostgreSQL, required Redis commands, and a responsive Celery worker)
- Frontend: `http://localhost:5173`
- PostgreSQL: `localhost:5432`
- Redis: `localhost:6379`

For the existing Windows local installation, the verified development PostgreSQL listener is `127.0.0.1:55432` and Redis 7.4.6 is `127.0.0.1:6379`. Set `DATABASE_URL` accordingly when running outside Compose. Do not copy real local passwords into this repository or the `.env.example` template.

## Environment configuration

See `.env.example` for the complete template. Important variables:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLAlchemy PostgreSQL connection URL |
| `REDIS_URL` | Redis GEO, location, and tracking data |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Celery transport and task results |
| `JWT_SECRET_KEY` | JWT signing key; generate a unique secret |
| `WEBHOOK_SECRET` | Payment webhook HMAC key |
| `ENABLE_ADMIN_REGISTRATION` | Enables non-production admin bootstrap; leave false normally |
| `ADMIN_REGISTRATION_TOKEN` | Required `X-Admin-Registration-Token` when admin bootstrap is enabled |
| `ENABLE_EVAL_ACTORS` | Enables demo/test actors only outside production; leave false normally |
| `CORS_ORIGINS` | Comma-separated allowed browser origins; set to the deployed frontend origin |
| `OFFER_TTL_SECONDS` | Rider offer lifetime |
| `RIDER_OFFLINE_SECONDS` | Rider offline threshold |

Never commit `.env`, real credentials, local databases, or generated secrets. Admin bootstrap and evaluation actor creation are disabled by default and rejected in production.

## Authentication and roles

Register or log in through `/api/auth/register` and `/api/auth/login`. Send the returned token as `Authorization: Bearer <token>`. Roles are `customer`, `restaurant`, `rider`, and `admin`. Admin bootstrap requires both `ENABLE_ADMIN_REGISTRATION=true` and a matching `X-Admin-Registration-Token`; it is unavailable in production. The frontend dashboard has an explicit administrator login form and does not create an administrator or embed a default password.

## Order, payment, and dispatch flow

Create orders with `POST /api/orders` and an `Idempotency-Key`. Payment webhooks verify the raw body using `HMAC-SHA256(WEBHOOK_SECRET, "<timestamp>.<raw request body>")` and `X-Signature: t=<unix seconds>,v1=<hex>`. Event IDs are replay-protected and timestamps older than five minutes are rejected.

When a restaurant marks an order `READY`, the same PostgreSQL transaction creates a dispatch outbox row. Celery finds nearby, online riders using Redis GEO and creates an expiring offer. PostgreSQL enforces one active assignment per order and rider capacity; row locks protect offer acceptance. Rejected/expired offers release their reservation and allow fallback dispatch. Repeated terminal offer history is retained without preventing a later offer from expiring.

`GET /api/orders/{id}/track` streams Redis-backed Server-Sent Events for payment, assignment, order status, and rider location. The support endpoint grounds responses in order records, rider Redis state, event history, and calculated ETA; unavailable data is reported rather than invented.

## Evaluation API contracts

All routes below are under `/api`. Unless specified otherwise, protected endpoints require `Authorization: Bearer <access_token>`.

| Method and path | Authentication | Request and response |
|---|---|---|
| `POST /orders` | Customer | JSON: `restaurant_id`, `items` (`name`, `quantity`, `price`), `delivery_lat`, `delivery_lng`; optional `Idempotency-Key`. Returns `id`, `status`, `total`; repeated keys for the same customer return the existing order. |
| `POST /orders/{order_id}/status` | Owning restaurant, assigned rider, or admin | JSON: `status`. Returns `id`, `status`, `total`; invalid transitions return 409. |
| `POST /riders/{rider_id}/location` | That rider | JSON: `lat`, `lng`, `heading`, `speed`. Returns `ok`, `rider_id`, `last_seen`. |
| `POST /riders/{rider_id}/offers/{offer_id}/accept` | That offer's rider | No body. Returns `accepted`, `offer_id`, `order_id`, `rider_id`. |
| `GET /riders/{rider_id}/offers` | That rider | No body. Returns `offers`, each containing `offer_id` and `order_id`. |
| `GET /orders/{order_id}` | Owning customer/restaurant, assigned rider, or admin | No body. Returns order/payment fields and item details. |
| `GET /orders/{order_id}/track` | Owning customer/restaurant, assigned rider, or admin | No body. Returns `text/event-stream` with `data:` JSON events. |
| `POST /payments/webhook` | No JWT; valid HMAC required | Raw JSON body: `id`, `type`, `data.order_id`, `data.amount`; signed as described above. Returns `received` and payment/idempotency status. |
| `POST /support/ask` | Owning customer/restaurant, assigned rider, or admin | JSON: `order_id`, `question`. Returns a grounded `answer`, order/location/events/delay data, and `grounded`. |
| `POST /eval/actors` | No JWT; local feature flag required | JSON: `riders`, `restaurants`, `customers`, `near.lat`, `near.lng`, `rider_capacity`. Returns actor arrays with IDs and short-lived access tokens. Disabled by default and rejected in production. |

`POST /auth/register` and `POST /auth/login` are also unauthenticated: register accepts `name`, `email`, `password`, optional `role`, `capacity`, `lat`, and `lng`; login accepts `email` and `password`. Both return `access_token`, `token_type`, `user_id`, and `role`. Admin registration additionally requires the bootstrap header described above.

## Migrations and tests

```powershell
cd backend
python -m alembic upgrade head
python -m pytest -q
```

The regular tests use an isolated SQLite fixture for API behavior. To include the real PostgreSQL integration tests, set `TOMATOX_POSTGRES_URL` to a disposable PostgreSQL test database and run the suite serially:

```powershell
$env:TOMATOX_POSTGRES_URL="postgresql+psycopg://user:password@127.0.0.1:5432/tomatox_test"
python -m pytest -q
```

The PostgreSQL tests exercise database constraints and concurrent transactions. Never point them at a database whose data must be preserved if a test or migration is still under development.

Build the frontend:

```powershell
cd frontend
npm ci
npm run build
```

## Demo actors and simulator

Set `ENABLE_EVAL_ACTORS=true` only for a local demo, then use the frontend's **Create Evaluation Actors** action. Evaluation actors are real database records and Redis locations, not mocks.

The load simulator is `scripts/simulator.py`. Start PostgreSQL, Redis 7, FastAPI, and a Celery worker first; configure `DATABASE_URL`, `WEBHOOK_SECRET`, and `ENABLE_EVAL_ACTORS=true`. It runs signed-payment orders through offer acceptance and delivery, then reports assignments, duplicate/capacity violations, failed jobs/workflows, observed Celery retries, API/queue latency, and total time. It creates persistent orders; use an isolated demo database and review its output before running a large scenario. Defaults are 100 riders and 300 orders; smaller runs can be selected with `--riders`, `--orders`, and `--workers`.

## Production notes

The Compose file is a single-host starting point, not a deployment. For production, use managed PostgreSQL and Redis, TLS, strong unique secrets, restricted network access, a production `CORS_ORIGINS` value, protected API documentation, backups, monitoring, and independently scaled Celery workers. Review Redis persistence/eviction policy and database migration procedures for the target environment. No deployment or repository publication is performed by this project setup.
