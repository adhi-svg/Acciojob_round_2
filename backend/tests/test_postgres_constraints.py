import os
import threading
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker


POSTGRES_URL = os.environ.get("TOMATOX_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="TOMATOX_POSTGRES_URL is required for PostgreSQL integration tests",
)


@pytest.fixture
def postgres_session():
    engine = create_engine(POSTGRES_URL, pool_size=5, max_overflow=10)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    yield session
    session.rollback()
    session.close()
    engine.dispose()


def test_rider_capacity_and_assignment_constraints(postgres_session):
    suffix = uuid4().hex[:12]
    rider_id = f"pg_rider_{suffix}"
    customer_id = f"pg_customer_{suffix}"
    restaurant_id = f"pg_restaurant_{suffix}"
    order_id = f"pg_order_{suffix}"

    postgres_session.execute(text(
        "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
        "VALUES (:id, 'Rider', :email, 'hash', 'rider', true, now())"
    ), {"id": rider_id, "email": f"{rider_id}@example.com"})
    postgres_session.execute(text(
        "INSERT INTO riders (id, name, capacity, active_order_count, available) "
        "VALUES (:id, 'Rider', 1, 0, true)"
    ), {"id": rider_id})
    postgres_session.execute(text(
        "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
        "VALUES (:id, 'Customer', :email, 'hash', 'customer', true, now())"
    ), {"id": customer_id, "email": f"{customer_id}@example.com"})
    postgres_session.execute(text(
        "INSERT INTO customers (id) VALUES (:id)"
    ), {"id": customer_id})
    postgres_session.execute(text(
        "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
        "VALUES (:id, 'Restaurant', :email, 'hash', 'restaurant', true, now())"
    ), {"id": restaurant_id, "email": f"{restaurant_id}@example.com"})
    postgres_session.execute(text(
        "INSERT INTO restaurants (id, name, lat, lng) "
        "VALUES (:id, 'Restaurant', 11.0, 76.9)"
    ), {"id": restaurant_id})
    postgres_session.execute(text(
        "INSERT INTO orders (id, customer_id, restaurant_id, status, subtotal, total, payment_status, created_at, updated_at) "
        "VALUES (:id, :customer_id, :restaurant_id, 'READY', 100, 100, 'PAID', now(), now())"
    ), {"id": order_id, "customer_id": customer_id, "restaurant_id": restaurant_id})
    postgres_session.commit()

    with pytest.raises(IntegrityError):
        postgres_session.execute(text(
            "UPDATE riders SET active_order_count = 2 WHERE id = :id"
        ), {"id": rider_id})
        postgres_session.commit()
    postgres_session.rollback()

    postgres_session.execute(text(
        "INSERT INTO assignments (order_id, rider_id, status, created_at) "
        "VALUES (:order_id, :rider_id, 'ACTIVE', now())"
    ), {"order_id": order_id, "rider_id": rider_id})
    postgres_session.commit()

    postgres_session.execute(text(
        "UPDATE riders SET active_order_count = 1 WHERE id = :id"
    ), {"id": rider_id})
    postgres_session.commit()

    with pytest.raises(IntegrityError):
        postgres_session.execute(text(
            "INSERT INTO assignments (order_id, rider_id, status, created_at) "
            "VALUES (:order_id, :rider_id, 'ACTIVE', now())"
        ), {"order_id": order_id, "rider_id": rider_id})
        postgres_session.commit()
    postgres_session.rollback()

    for offer_id in (f"pg_expired_a_{suffix}", f"pg_expired_b_{suffix}"):
        postgres_session.execute(text(
            "INSERT INTO rider_offers (id, order_id, rider_id, status, expires_at, created_at) "
            "VALUES (:id, :order_id, :rider_id, 'EXPIRED', now(), now())"
        ), {"id": offer_id, "order_id": order_id, "rider_id": rider_id})
    postgres_session.commit()
    assert postgres_session.execute(text(
        "SELECT count(*) FROM rider_offers "
        "WHERE order_id = :order_id AND rider_id = :rider_id AND status = 'EXPIRED'"
    ), {"order_id": order_id, "rider_id": rider_id}).scalar_one() == 2


def test_concurrent_assignment_has_one_winner():
    engine = create_engine(POSTGRES_URL, pool_size=5, max_overflow=10)
    suffix = uuid4().hex[:12]
    rider_id = f"pg_race_rider_{suffix}"
    customer_id = f"pg_race_customer_{suffix}"
    restaurant_id = f"pg_race_restaurant_{suffix}"
    order_id = f"pg_race_order_{suffix}"

    with engine.begin() as setup:
        setup.execute(text(
            "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
            "VALUES (:id, 'Rider', :email, 'hash', 'rider', true, now())"
        ), {"id": rider_id, "email": f"{rider_id}@example.com"})
        setup.execute(text(
            "INSERT INTO riders (id, name, capacity, active_order_count, available) "
            "VALUES (:id, 'Rider', 2, 0, true)"
        ), {"id": rider_id})
        setup.execute(text(
            "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
            "VALUES (:id, 'Customer', :email, 'hash', 'customer', true, now())"
        ), {"id": customer_id, "email": f"{customer_id}@example.com"})
        setup.execute(text("INSERT INTO customers (id) VALUES (:id)"), {"id": customer_id})
        setup.execute(text(
            "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
            "VALUES (:id, 'Restaurant', :email, 'hash', 'restaurant', true, now())"
        ), {"id": restaurant_id, "email": f"{restaurant_id}@example.com"})
        setup.execute(text(
            "INSERT INTO restaurants (id, name, lat, lng) "
            "VALUES (:id, 'Restaurant', 11.0, 76.9)"
        ), {"id": restaurant_id})
        setup.execute(text(
            "INSERT INTO orders (id, customer_id, restaurant_id, status, subtotal, total, payment_status, created_at, updated_at) "
            "VALUES (:id, :customer_id, :restaurant_id, 'READY', 100, 100, 'PAID', now(), now())"
        ), {"id": order_id, "customer_id": customer_id, "restaurant_id": restaurant_id})

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def assign():
        session = sessionmaker(bind=engine)()
        try:
            barrier.wait()
            with session.begin():
                session.execute(text(
                    "INSERT INTO assignments (order_id, rider_id, status, created_at) "
                    "VALUES (:order_id, :rider_id, 'ACTIVE', now())"
                ), {"order_id": order_id, "rider_id": rider_id})
            results.append("committed")
        except IntegrityError:
            results.append("blocked")
        finally:
            session.close()

    threads = [threading.Thread(target=assign) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    count = engine.connect().execute(text(
        "SELECT count(*) FROM assignments WHERE order_id = :order_id"
    ), {"order_id": order_id}).scalar()
    engine.dispose()

    assert results.count("committed") == 1
    assert results.count("blocked") == 1
    assert count == 1


def test_concurrent_capacity_reservation_has_one_winner():
    engine = create_engine(POSTGRES_URL, pool_size=5, max_overflow=10)
    suffix = uuid4().hex[:12]
    rider_id = f"pg_cap_rider_{suffix}"

    with engine.begin() as setup:
        setup.execute(text(
            "INSERT INTO users (id, name, email, password_hash, role, is_active, created_at) "
            "VALUES (:id, 'Capacity Rider', :email, 'hash', 'rider', true, now())"
        ), {"id": rider_id, "email": f"{rider_id}@example.com"})
        setup.execute(text(
            "INSERT INTO riders (id, name, capacity, active_order_count, available) "
            "VALUES (:id, 'Capacity Rider', 1, 0, true)"
        ), {"id": rider_id})

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def reserve():
        session = sessionmaker(bind=engine)()
        try:
            barrier.wait()
            with session.begin():
                updated = session.execute(text(
                    "UPDATE riders SET active_order_count = active_order_count + 1 "
                    "WHERE id = :id AND active_order_count < capacity "
                    "RETURNING id"
                ), {"id": rider_id}).first()
                results.append("committed" if updated else "blocked")
        except Exception as exc:
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=reserve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with engine.connect() as connection:
        count = connection.execute(text(
            "SELECT active_order_count FROM riders WHERE id = :id"
        ), {"id": rider_id}).scalar()
    engine.dispose()

    assert results.count("committed") == 1
    assert results.count("blocked") == 1
    assert not errors, f"Unexpected reservation errors: {errors!r}"
    assert count == 1
