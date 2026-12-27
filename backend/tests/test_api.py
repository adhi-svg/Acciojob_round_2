import hashlib
import hmac
import time
import pytest


def register(client, name, role, capacity=1, lat=11.0168, lng=76.9558):
    headers = (
        {"X-Admin-Registration-Token": "test-only-admin-registration-token"}
        if role == "admin"
        else None
    )
    response = client.post("/api/auth/register", json={
        "name": name,
        "email": f"{name.lower().replace(' ', '')}@example.com",
        "password": "StrongPass123",
        "role": role,
        "capacity": capacity,
        "lat": lat,
        "lng": lng,
    }, headers=headers)
    assert response.status_code == 200
    return response.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_register_login_and_role_restriction(client):
    customer = register(client, "Customer One", "customer")
    login = client.post("/api/auth/login", json={
        "email": "customerone@example.com",
        "password": "StrongPass123",
    })
    assert login.status_code == 200
    bad = client.post("/api/auth/login", json={
        "email": "customerone@example.com",
        "password": "wrong",
    })
    assert bad.status_code == 401
    response = client.post("/api/orders", headers=auth(customer["access_token"]), json={
        "restaurant_id": "missing",
        "items": [{"name": "Dosa", "quantity": 1, "price": 100}],
        "delivery_lat": 11.02,
        "delivery_lng": 76.96,
    })
    assert response.status_code == 404


def test_admin_registration_is_disabled_without_explicit_configuration(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "enable_admin_registration", False)
    response = client.post("/api/auth/register", json={
        "name": "Unapproved Admin",
        "email": "unapproved-admin@example.com",
        "password": "StrongPass123",
        "role": "admin",
    })
    assert response.status_code == 403


def test_admin_registration_requires_bootstrap_token_and_is_forbidden_in_production(client, monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "enable_admin_registration", True)
    monkeypatch.setattr(settings, "admin_registration_token", "test-bootstrap-token")
    body = {
        "name": "Bootstrap Admin",
        "email": "bootstrap-admin@example.com",
        "password": "StrongPass123",
        "role": "admin",
    }
    assert client.post("/api/auth/register", json=body).status_code == 403
    assert client.post(
        "/api/auth/register",
        json=body,
        headers={"X-Admin-Registration-Token": "wrong-token"},
    ).status_code == 403
    assert client.post(
        "/api/auth/register",
        json=body,
        headers={"X-Admin-Registration-Token": "test-bootstrap-token"},
    ).status_code == 200

    monkeypatch.setattr(settings, "environment", "production")
    assert client.post(
        "/api/auth/register",
        json={**body, "email": "production-admin@example.com"},
        headers={"X-Admin-Registration-Token": "test-bootstrap-token"},
    ).status_code == 403


def test_production_settings_reject_placeholder_secrets_and_wildcard_cors():
    from pydantic import ValidationError
    from app.core.config import Settings

    with pytest.raises(ValidationError, match="Invalid production settings"):
        Settings(
            environment="production",
            database_url="postgresql+psycopg://user:password@localhost/tomatox",
            jwt_secret_key="replace-with-a-long-random-secret",
            webhook_secret="replace-with-a-random-webhook-secret",
            cors_origins="*",
            enable_eval_actors=False,
            enable_admin_registration=False,
        )

    settings = Settings(
        environment="production",
        database_url="postgresql+psycopg://user:password@localhost/tomatox",
        jwt_secret_key="a" * 40,
        webhook_secret="b" * 40,
        cors_origins="https://app.example.com",
        enable_eval_actors=False,
        enable_admin_registration=False,
    )
    assert settings.environment == "production"


def test_order_details_tracking_support_and_status_are_scoped_to_assigned_rider(client, db):
    from app.models import Assignment, Order

    customer = register(client, "Scoped Customer", "customer")
    other_customer = register(client, "Other Scoped Customer", "customer")
    restaurant = register(client, "Scoped Restaurant", "restaurant")
    rider = register(client, "Assigned Scoped Rider", "rider")
    other_rider = register(client, "Other Scoped Rider", "rider")
    created = client.post(
        "/api/orders",
        headers=auth(customer["access_token"]),
        json={
            "restaurant_id": restaurant["user_id"],
            "items": [{"name": "Meal", "quantity": 1, "price": 100}],
            "delivery_lat": 11.02,
            "delivery_lng": 76.96,
        },
    )
    order_id = created.json()["id"]
    order = db.get(Order, order_id)
    order.status = "READY"
    order.payment_status = "SUCCEEDED"
    db.commit()

    assert client.get(
        f"/api/orders/{order_id}",
        headers=auth(other_customer["access_token"]),
    ).status_code == 403
    assert client.get(
        f"/api/orders/{order_id}",
        headers=auth(other_rider["access_token"]),
    ).status_code == 403
    assert client.get(
        f"/api/orders/{order_id}/track",
        headers=auth(other_rider["access_token"]),
    ).status_code == 403
    assert client.post(
        "/api/support/ask",
        headers=auth(other_rider["access_token"]),
        json={"order_id": order_id, "question": "Where is the order?"},
    ).status_code == 403
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(other_rider["access_token"]),
        json={"status": "PICKED_UP"},
    ).status_code == 403

    order.assigned_rider_id = rider["user_id"]
    db.add(Assignment(order_id=order_id, rider_id=rider["user_id"], status="ACTIVE"))
    db.commit()
    assigned_response = client.get(
        f"/api/orders/{order_id}",
        headers=auth(rider["access_token"]),
    )
    assert assigned_response.status_code == 200
    assert assigned_response.json()["assigned_rider_id"] == rider["user_id"]
    assert client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(rider["access_token"]),
        json={"status": "PICKED_UP"},
    ).status_code == 200


def test_order_idempotency_payment_gating_and_valid_webhook(client):
    customer = register(client, "Customer Two", "customer")
    restaurant = register(client, "Restaurant Two", "restaurant")
    headers = auth(customer["access_token"])
    body = {
        "restaurant_id": restaurant["user_id"],
        "items": [{"name": "Dosa", "quantity": 2, "price": 125}],
        "delivery_lat": 11.02,
        "delivery_lng": 76.96,
    }
    first = client.post("/api/orders", headers={**headers, "Idempotency-Key": "order-key-1"}, json=body)
    second = client.post("/api/orders", headers={**headers, "Idempotency-Key": "order-key-1"}, json=body)
    assert first.status_code == 201
    assert second.status_code in {200, 201}
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["total"] == 250

    order_id = first.json()["id"]
    blocked = client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(restaurant["access_token"]),
        json={"status": "ACCEPTED"},
    )
    assert blocked.status_code == 409

    timestamp = int(time.time())
    payload = {
        "id": "payment_event_001",
        "type": "payment.succeeded",
        "data": {"order_id": order_id, "amount": 250},
    }
    import json
    raw = json.dumps(payload).encode()
    digest = hmac.new(b"whsec_test", f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    webhook = client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"X-Signature": f"t={timestamp},v1={digest}", "Content-Type": "application/json"},
    )
    assert webhook.status_code == 200

    accepted = client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(restaurant["access_token"]),
        json={"status": "ACCEPTED"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"


def test_illegal_transition_and_payment_amount(client):
    customer = register(client, "Customer Three", "customer")
    restaurant = register(client, "Restaurant Three", "restaurant")
    order = client.post("/api/orders", headers=auth(customer["access_token"]), json={
        "restaurant_id": restaurant["user_id"],
        "items": [{"name": "Idli", "quantity": 1, "price": 80}],
        "delivery_lat": 11.02,
        "delivery_lng": 76.96,
    })
    order_id = order.json()["id"]
    illegal = client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(restaurant["access_token"]),
        json={"status": "DELIVERED"},
    )
    assert illegal.status_code == 409


def test_eval_actor_contract(client, monkeypatch):
    class RedisActorStore:
        def geoadd(self, *args):
            return 1

        def hset(self, *args, **kwargs):
            return 1

        def zadd(self, *args):
            return 1

    monkeypatch.setattr("app.api.eval.get_redis", lambda: RedisActorStore())
    response = client.post("/api/eval/actors", json={
        "riders": 3,
        "restaurants": 2,
        "customers": 2,
        "near": {"lat": 11.0168, "lng": 76.9558},
        "rider_capacity": 2,
    })
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"riders", "restaurants", "customers"}
    assert data["riders"][0]["capacity"] == 2
    assert data["riders"][0]["id"] == "rider_001"
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "environment", "production")
    blocked = client.post("/api/eval/actors", json={
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 11.0168, "lng": 76.9558},
        "rider_capacity": 1,
    })
    assert blocked.status_code == 404


def test_eval_actor_storage_failure_is_not_reported_as_success(client, monkeypatch, db):
    from redis.exceptions import ResponseError
    from app.models import User

    class RedisWithoutGeo:
        def geoadd(self, *args):
            raise ResponseError("unknown command 'GEOADD'")

    monkeypatch.setattr("app.api.eval.get_redis", lambda: RedisWithoutGeo())
    response = client.post("/api/eval/actors", json={
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 11.0168, "lng": 76.9558},
        "rider_capacity": 1,
    })
    assert response.status_code == 503
    assert db.query(User).filter(User.id == "rider_001").first() is None


def test_invalid_location_coordinates(client):
    rider = register(client, "Rider Bad", "rider")
    response = client.post(
        "/api/riders/rider_bad/location",
        headers=auth(rider["access_token"]),
        json={"lat": 91, "lng": 76.9, "heading": 90, "speed": 20},
    )
    assert response.status_code == 422


def test_expired_offer_late_acceptance(client, db):
    from datetime import datetime, timedelta, timezone
    from app.models import RiderOffer, Outbox, Rider, User

    rider = register(client, "Rider Timeout", "rider")
    rider_id = rider["user_id"]
    rider_profile = db.get(Rider, rider_id)
    rider_profile.last_seen_at = datetime.now(timezone.utc)
    customer = register(client, "Customer Timeout", "customer")
    restaurant = register(client, "Restaurant Timeout", "restaurant")
    order = client.post("/api/orders", headers=auth(customer["access_token"]), json={
        "restaurant_id": restaurant["user_id"],
        "items": [{"name": "Rice", "quantity": 1, "price": 100}],
        "delivery_lat": 11.02,
        "delivery_lng": 76.96,
    })
    order_id = order.json()["id"]
    timestamp = int(time.time())
    payload = {
        "id": "timeout_payment",
        "type": "payment.succeeded",
        "data": {"order_id": order_id, "amount": 100},
    }
    import json
    raw = json.dumps(payload).encode()
    digest = hmac.new(b"whsec_test", f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    client.post("/api/payments/webhook", content=raw, headers={
        "X-Signature": f"t={timestamp},v1={digest}",
        "Content-Type": "application/json",
    })
    client.post(f"/api/orders/{order_id}/status",
                headers=auth(restaurant["access_token"]), json={"status": "ACCEPTED"})
    client.post(f"/api/orders/{order_id}/status",
                headers=auth(restaurant["access_token"]), json={"status": "READY"})
    offer = RiderOffer(
        id="offer_timeout",
        order_id=order_id,
        rider_id=rider_id,
        status="PENDING",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    db.add(offer)
    existing_outbox = db.query(Outbox).filter(Outbox.order_id == order_id).first()
    if existing_outbox:
        existing_outbox.published = True
    db.commit()

    response = client.post(
        f"/api/riders/{rider_id}/offers/offer_timeout/accept",
        headers=auth(rider["access_token"]),
    )
    assert response.status_code == 410
    db.expire_all()
    assert db.get(RiderOffer, "offer_timeout").status == "EXPIRED"


def test_payment_replay_and_wrong_amount(client):
    customer = register(client, "Customer Replay", "customer")
    restaurant = register(client, "Restaurant Replay", "restaurant")
    created = client.post("/api/orders", headers=auth(customer["access_token"]), json={
        "restaurant_id": restaurant["user_id"],
        "items": [{"name": "Meal", "quantity": 1, "price": 220}],
        "delivery_lat": 11.02,
        "delivery_lng": 76.96,
    })
    order_id = created.json()["id"]

    def send(event_id, amount):
        timestamp = int(time.time())
        import json
        payload = {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": amount},
        }
        raw = json.dumps(payload).encode()
        digest = hmac.new(b"whsec_test", f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
        return client.post("/api/payments/webhook", content=raw, headers={
            "X-Signature": f"t={timestamp},v1={digest}",
            "Content-Type": "application/json",
        })

    wrong = send("wrong_amount", 221)
    assert wrong.status_code == 400
    first = send("replay_event", 220)
    assert first.status_code == 200
    replay = send("replay_event", 220)
    assert replay.status_code == 200
    assert replay.json().get("idempotent") is True


def test_invalid_signature_and_missing_support_order(client):
    payload = b'{"id":"invalid","type":"payment.succeeded","data":{"order_id":"missing","amount":1}}'
    timestamp = int(time.time())
    response = client.post(
        "/api/payments/webhook",
        content=payload,
        headers={
            "X-Signature": f"t={timestamp},v1={'0' * 64}",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 401

    customer = register(client, "Support Customer", "customer")
    support = client.post(
        "/api/support/ask",
        headers=auth(customer["access_token"]),
        json={"order_id": "missing_order", "question": "Where is my order?"},
    )
    assert support.status_code == 200
    assert "cannot find" in support.json()["answer"].lower()


def test_live_dispatch_data_uses_stored_locations_and_requires_admin(client, db, monkeypatch):
    admin = register(client, "Dispatch Admin", "admin")
    rider = register(client, "Dispatch Rider", "rider", lat=11.0, lng=76.9)
    restaurant = register(client, "Dispatch Restaurant", "restaurant", lat=11.1, lng=77.0)

    class RedisLocations:
        def hgetall(self, key):
            if key.endswith(rider["user_id"]):
                return {"lat": "11.25", "lng": "76.75"}
            return {}

    monkeypatch.setattr("app.api.riders.get_redis", lambda: RedisLocations())
    unauthorized = client.get("/api/riders/live", headers=auth(rider["access_token"]))
    assert unauthorized.status_code == 403

    response = client.get("/api/riders/live", headers=auth(admin["access_token"]))
    assert response.status_code == 200
    data = response.json()
    rider_data = next(item for item in data["riders"] if item["id"] == rider["user_id"])
    restaurant_data = next(item for item in data["restaurants"] if item["id"] == restaurant["user_id"])
    assert (rider_data["lat"], rider_data["lng"]) == (11.25, 76.75)
    assert (restaurant_data["lat"], restaurant_data["lng"]) == (11.1, 77.0)


def test_health_reports_missing_redis_geo_commands(client, monkeypatch):
    from redis.exceptions import ResponseError

    class RedisWithoutGeo:
        def ping(self):
            return True

        def geosearch(self, *args, **kwargs):
            raise ResponseError("unknown command 'GEOSEARCH'")

    class CeleryInspector:
        def ping(self):
            return {"test-worker": {"ok": "pong"}}

    class CeleryControl:
        def inspect(self, timeout):
            return CeleryInspector()

    class CeleryHealth:
        control = CeleryControl()

    monkeypatch.setattr("app.main.get_redis", lambda: RedisWithoutGeo())
    monkeypatch.setattr("app.main.celery_app", CeleryHealth())
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["redis"] == "unavailable: ResponseError"
    assert response.json()["celery"] == "ok"
