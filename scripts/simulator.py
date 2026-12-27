import argparse
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import httpx


BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Assignment, Order, Outbox, Rider, RiderOffer
from app.workers.celery_app import celery_app


thread_clients = threading.local()


def api_client(base_url: str) -> httpx.Client:
    client = getattr(thread_clients, "client", None)
    if client is None:
        client = httpx.Client(base_url=base_url, timeout=30)
        thread_clients.client = client
    return client


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2)


def create_order(
    index: int,
    run_id: str,
    actors: dict,
    base_url: str,
    webhook_secret: str,
    near: dict[str, float],
    api_latencies: list[float],
) -> dict:
    client = api_client(base_url)
    customer = actors["customers"][index % len(actors["customers"])]
    restaurant = actors["restaurants"][index % len(actors["restaurants"])]
    idempotency_key = f"sim-{run_id}-{index}"
    body = {
        "restaurant_id": restaurant["id"],
        "items": [{"name": "Meal", "quantity": 1, "price": 250}],
        "delivery_lat": near["lat"] + (index % 10) * 0.001,
        "delivery_lng": near["lng"] + (index % 10) * 0.001,
    }

    def request(method: str, path: str, **kwargs):
        started = time.perf_counter()
        response = client.request(method, path, **kwargs)
        api_latencies.append((time.perf_counter() - started) * 1000)
        return response

    try:
        created = request(
            "POST",
            "/api/orders",
            headers={**auth(customer["token"]), "Idempotency-Key": idempotency_key},
            json=body,
        )
        if created.status_code not in (200, 201):
            return {"ok": False, "stage": "create", "status": created.status_code}
        order_id = created.json()["id"]
        amount = created.json()["total"]

        event = {
            "id": f"sim-payment-{run_id}-{index}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": amount},
        }
        raw = json.dumps(event, separators=(",", ":")).encode()
        timestamp = int(time.time())
        digest = hmac.new(
            webhook_secret.encode(),
            f"{timestamp}.".encode() + raw,
            hashlib.sha256,
        ).hexdigest()
        paid = request(
            "POST",
            "/api/payments/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Signature": f"t={timestamp},v1={digest}"},
        )
        if paid.status_code != 200:
            return {"ok": False, "stage": "payment", "status": paid.status_code, "order_id": order_id}

        accepted = request(
            "POST",
            f"/api/orders/{order_id}/status",
            headers=auth(restaurant["token"]),
            json={"status": "ACCEPTED"},
        )
        if accepted.status_code != 200:
            return {"ok": False, "stage": "restaurant_accept", "status": accepted.status_code, "order_id": order_id}
        ready = request(
            "POST",
            f"/api/orders/{order_id}/status",
            headers=auth(restaurant["token"]),
            json={"status": "READY"},
        )
        if ready.status_code != 200:
            return {"ok": False, "stage": "ready", "status": ready.status_code, "order_id": order_id}
        return {"ok": True, "order_id": order_id}
    except httpx.HTTPError as exc:
        return {"ok": False, "stage": "request", "error": type(exc).__name__}


def dispatch_orders(order_ids: list[str], timeout: int) -> tuple[list[dict], int]:
    results = []
    retries = 0
    for order_id in order_ids:
        started = time.perf_counter()
        submitted_at = time.time()
        task_id = f"sim-{uuid4().hex}"
        task = celery_app.send_task(
            "app.workers.dispatch.dispatch_order",
            args=[order_id, submitted_at],
            task_id=task_id,
        )
        try:
            value = task.get(timeout=timeout, propagate=True)
            retries += value.get("retry_count", 0)
            results.append({
                "order_id": order_id,
                "ok": True,
                "status": value.get("status"),
                "queue_latency_ms": value.get("queue_latency_ms"),
                "task_round_trip_ms": round((time.perf_counter() - started) * 1000, 2),
            })
        except Exception as exc:
            results.append({
                "order_id": order_id,
                "ok": False,
                "error": type(exc).__name__,
                "queue_latency_ms": None,
                "task_round_trip_ms": round((time.perf_counter() - started) * 1000, 2),
            })
    return results, retries


def unassigned_ready(session: Session, order_ids: list[str]) -> list[str]:
    return [
        order_id
        for (order_id,) in session.query(Order.id).join(
            Outbox, Outbox.order_id == Order.id
        ).filter(
            Order.id.in_(order_ids),
            Order.status == "READY",
            Order.assigned_rider_id.is_(None),
        ).all()
    ]


def pending_offers(session: Session, order_ids: list[str]) -> list[tuple[str, str, str]]:
    if not order_ids:
        return []
    return [
        (offer_id, order_id, rider_id)
        for offer_id, order_id, rider_id in session.query(
            RiderOffer.id, RiderOffer.order_id, RiderOffer.rider_id
        ).filter(
            RiderOffer.order_id.in_(order_ids),
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at > datetime.now(timezone.utc),
        ).all()
    ]


def start_rider_heartbeats(
    actors: dict,
    base_url: str,
    near: dict[str, float],
    workers: int,
    api_latencies: list[float],
) -> tuple[threading.Event, threading.Thread, list[int]]:
    stop = threading.Event()
    failures = [0]

    def ping(rider: dict) -> None:
        client = api_client(base_url)
        started = time.perf_counter()
        try:
            response = client.post(
                f"/api/riders/{rider['id']}/location",
                headers=auth(rider["token"]),
                json={
                    "lat": near["lat"],
                    "lng": near["lng"],
                    "heading": 0,
                    "speed": 0,
                },
            )
            api_latencies.append((time.perf_counter() - started) * 1000)
            if response.status_code != 200:
                failures[0] += 1
        except httpx.HTTPError:
            api_latencies.append((time.perf_counter() - started) * 1000)
            failures[0] += 1

    def maintain_locations() -> None:
        while not stop.is_set():
            cycle_started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(ping, actors["riders"]))
            stop.wait(max(0, 15 - (time.monotonic() - cycle_started)))

    thread = threading.Thread(target=maintain_locations, name="rider-location-heartbeat", daemon=True)
    thread.start()
    return stop, thread, failures


def accept_and_deliver(
    offer: tuple[str, str, str],
    riders: dict[str, dict],
    base_url: str,
    api_latencies: list[float],
) -> dict:
    offer_id, order_id, rider_id = offer
    rider = riders.get(rider_id)
    if rider is None:
        return {"order_id": order_id, "ok": False, "stage": "missing_rider_actor"}
    client = api_client(base_url)
    headers = auth(rider["token"])
    for action in ("accept",):
        started = time.perf_counter()
        response = client.post(
            f"/api/riders/{rider_id}/offers/{offer_id}/{action}",
            headers=headers,
        )
        api_latencies.append((time.perf_counter() - started) * 1000)
        if response.status_code != 200:
            return {"order_id": order_id, "ok": False, "stage": action, "status": response.status_code}
    for status in ("PICKED_UP", "DELIVERED"):
        started = time.perf_counter()
        response = client.post(
            f"/api/orders/{order_id}/status",
            headers=headers,
            json={"status": status},
        )
        api_latencies.append((time.perf_counter() - started) * 1000)
        if response.status_code != 200:
            return {"order_id": order_id, "ok": False, "stage": status, "status": response.status_code}
    return {"order_id": order_id, "ok": True}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a real TomatoX order-to-delivery load scenario.")
    parser.add_argument("--base-url", default=os.getenv("TOMATOX_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=300)
    parser.add_argument("--workers", type=int, default=30)
    parser.add_argument("--dispatch-timeout", type=int, default=600)
    parser.add_argument("--resume-run-id")
    parser.add_argument("--near-lat", type=float, default=11.0168)
    parser.add_argument("--near-lng", type=float, default=76.9558)
    args = parser.parse_args()

    settings = get_settings()
    webhook_secret = os.getenv("WEBHOOK_SECRET", settings.webhook_secret)
    database_url = os.getenv("DATABASE_URL", settings.database_url)
    if not webhook_secret:
        raise SystemExit("WEBHOOK_SECRET must be configured; no payment requests were sent.")
    if database_url.startswith("sqlite"):
        raise SystemExit("A real PostgreSQL DATABASE_URL is required; SQLite is not supported by this simulator.")
    if args.riders < 1 or args.orders < 1 or args.workers < 1:
        raise SystemExit("riders, orders, and workers must be positive integers.")

    started = time.perf_counter()
    run_id = args.resume_run_id or uuid4().hex[:12]
    near = {"lat": args.near_lat, "lng": args.near_lng}
    api_latencies: list[float] = []
    with httpx.Client(base_url=args.base_url, timeout=60) as client:
        actors_response = client.post("/api/eval/actors", json={
            "riders": args.riders,
            "restaurants": min(10, args.riders),
            "customers": min(20, args.orders),
            "near": near,
            "rider_capacity": 2,
        })
        if actors_response.status_code != 200:
            raise SystemExit(f"Could not seed evaluation actors: HTTP {actors_response.status_code}")
        actors = actors_response.json()

    riders = {rider["id"]: rider for rider in actors["riders"]}
    engine = create_engine(database_url, pool_size=min(args.workers + 5, 40), max_overflow=10)
    created = []
    create_failures = []
    if args.resume_run_id:
        with Session(engine) as session:
            created = [
                order_id
                for (order_id,) in session.query(Order.id).filter(
                    Order.idempotency_key.like(f"sim-{run_id}-%"),
                ).all()
            ]
        if not created:
            raise SystemExit(f"No persisted simulator orders were found for run {run_id}.")
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [
                pool.submit(
                    create_order, index, run_id, actors, args.base_url, webhook_secret, near, api_latencies
                )
                for index in range(args.orders)
            ]
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                if result["ok"]:
                    created.append(result["order_id"])
                else:
                    create_failures.append(result)

    dispatch_results = []
    delivery_results = []
    retries_observed = 0
    dispatch_cycles = 0
    heartbeat_stop, heartbeat_thread, heartbeat_failures = start_rider_heartbeats(
        actors, args.base_url, near, args.workers, api_latencies
    )
    try:
        with Session(engine) as session:
            remaining = unassigned_ready(session, created)
            for _ in range(10):
                if not remaining:
                    break
                dispatch_cycles += 1
                offers = pending_offers(session, remaining)
                if offers:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                        futures = [
                            pool.submit(accept_and_deliver, offer, riders, args.base_url, api_latencies)
                            for offer in offers
                        ]
                        delivery_results.extend(future.result() for future in concurrent.futures.as_completed(futures))
                remaining = unassigned_ready(session, created)
                batch_dispatched = False
                to_process = list(remaining)
                for offset in range(0, len(to_process), 10):
                    batch = to_process[offset:offset + 10]
                    cycle_results, cycle_retries = dispatch_orders(batch, args.dispatch_timeout)
                    dispatch_results.extend(cycle_results)
                    retries_observed += cycle_retries
                    batch_offers = pending_offers(session, batch)
                    if batch_offers:
                        batch_dispatched = True
                        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                            futures = [
                                pool.submit(accept_and_deliver, offer, riders, args.base_url, api_latencies)
                                for offer in batch_offers
                            ]
                            delivery_results.extend(future.result() for future in concurrent.futures.as_completed(futures))
                    remaining = unassigned_ready(session, created)
                if remaining and not batch_dispatched:
                    break
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=20)

    with Session(engine) as session:
        successful_assignments = session.query(Assignment).filter(
            Assignment.order_id.in_(created),
        ).count() if created else 0
        duplicate_assignments = session.query(Assignment.order_id).filter(
            Assignment.order_id.in_(created),
        ).group_by(Assignment.order_id).having(
            func.count(Assignment.id) > 1
        ).count() if created else 0
        capacity_violations = session.query(Rider).filter(
            Rider.active_order_count > Rider.capacity,
        ).count()

    task_failures = sum(1 for result in dispatch_results if not result["ok"])
    delivery_failures = sum(1 for result in delivery_results if not result["ok"])
    queue_latencies = [
        result["queue_latency_ms"]
        for result in dispatch_results
        if result["queue_latency_ms"] is not None
    ]
    task_latencies = [result["task_round_trip_ms"] for result in dispatch_results]
    total_seconds = time.perf_counter() - started
    print(json.dumps({
        "run_id": run_id,
        "riders_requested": args.riders,
        "orders_requested": args.orders,
        "orders_created_and_ready": len(created),
        "create_or_payment_failures": len(create_failures),
        "offers_processed": len(delivery_results),
        "successful_assignments": successful_assignments,
        "orders_unassigned": len(remaining),
        "duplicate_assignments": duplicate_assignments,
        "capacity_violations": capacity_violations,
        "failed_dispatch_jobs": task_failures,
        "failed_delivery_workflows": delivery_failures,
        "failed_rider_location_updates": heartbeat_failures[0],
        "retry_transitions_observed": retries_observed,
        "queue_latency_ms_p50": round(statistics.median(queue_latencies), 2) if queue_latencies else 0,
        "queue_latency_ms_p95": p95(queue_latencies),
        "dispatch_task_round_trip_ms_p50": round(statistics.median(task_latencies), 2) if task_latencies else 0,
        "dispatch_task_round_trip_ms_p95": p95(task_latencies),
        "api_latency_ms_p50": round(statistics.median(api_latencies), 2) if api_latencies else 0,
        "api_latency_ms_p95": p95(api_latencies),
        "total_processing_seconds": round(total_seconds, 2),
        "dispatch_cycles": dispatch_cycles,
    }, indent=2))
    engine.dispose()


if __name__ == "__main__":
    main()
