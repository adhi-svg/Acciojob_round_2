from datetime import datetime, timezone
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database import get_db
from app.models import Customer, Restaurant, Rider, User
from app.schemas import EvalRequest
from app.security.auth import create_access_token, hash_password
from app.services.redis_service import get_redis

router = APIRouter(prefix="/api/eval", tags=["evaluation"])


@router.post("/actors")
def create_actors(payload: EvalRequest, db: Session = Depends(get_db)):
    settings = get_settings()
    if settings.environment.strip().lower() == "production" or not settings.enable_eval_actors:
        raise HTTPException(status_code=404, detail="Evaluation actors are disabled")
    try:
        lat = float(payload.near["lat"])
        lng = float(payload.near["lng"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="near must contain lat and lng") from exc
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise HTTPException(status_code=400, detail="Invalid near coordinates")

    riders = []
    restaurants = []
    customers = []
    redis = get_redis()
    for index in range(1, payload.riders + 1):
        rider_id = f"rider_{index:03d}"
        user = db.get(User, rider_id)
        if user is None:
            user = User(id=rider_id, name=f"Evaluation Rider {index}", email=f"{rider_id}@eval.local",
                        password_hash=hash_password("EvalPass123"), role="rider")
            db.add(user)
            db.flush()
            db.add(Rider(id=rider_id, name=f"Evaluation Rider {index}", capacity=payload.rider_capacity,
                         active_order_count=0, available=True, last_seen_at=datetime.now(timezone.utc)))
        else:
            rider_profile = db.get(Rider, rider_id)
            if rider_profile is not None:
                rider_profile.available = True
                rider_profile.last_seen_at = datetime.now(timezone.utc)
        riders.append({"id": rider_id, "token": create_access_token(rider_id, "rider"),
                       "capacity": payload.rider_capacity})
        angle = (index * 137.508) % 360
        radius = (index % 20) * 0.0008
        r_lat = lat + radius * (1 if angle < 180 else -1)
        r_lng = lng + radius * (1 if angle % 180 < 90 else -1)
        try:
            redis.geoadd("tomatox:riders:geo", (r_lng, r_lat, rider_id))
            redis.hset(f"tomatox:rider:{rider_id}", mapping={
                "lat": r_lat, "lng": r_lng, "heading": 0, "speed": 0,
                "last_seen": datetime.now(timezone.utc).isoformat(),
            })
            redis.zadd("tomatox:riders:last_seen", {rider_id: datetime.now(timezone.utc).timestamp()})
        except RedisError as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="Redis rider-location storage is unavailable") from exc

    for index in range(1, payload.restaurants + 1):
        restaurant_id = f"restaurant_{index:03d}"
        user = db.get(User, restaurant_id)
        if user is None:
            user = User(id=restaurant_id, name=f"Evaluation Restaurant {index}",
                        email=f"{restaurant_id}@eval.local", password_hash=hash_password("EvalPass123"),
                        role="restaurant")
            db.add(user)
            db.flush()
            db.add(Restaurant(id=restaurant_id, name=f"Evaluation Restaurant {index}",
                              lat=lat + (index % 5) * 0.001, lng=lng + (index % 5) * 0.001))
        restaurants.append({"id": restaurant_id, "token": create_access_token(restaurant_id, "restaurant")})

    for index in range(1, payload.customers + 1):
        customer_id = f"customer_{index:03d}"
        user = db.get(User, customer_id)
        if user is None:
            user = User(id=customer_id, name=f"Evaluation Customer {index}",
                        email=f"{customer_id}@eval.local", password_hash=hash_password("EvalPass123"),
                        role="customer")
            db.add(user)
            db.flush()
            db.add(Customer(id=customer_id, lat=lat + (index % 10) * 0.001,
                            lng=lng + (index % 10) * 0.001))
        customers.append({"id": customer_id, "token": create_access_token(customer_id, "customer")})
    db.commit()
    return {"riders": riders, "restaurants": restaurants, "customers": customers}
