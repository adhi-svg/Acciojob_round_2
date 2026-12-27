from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Assignment, Customer, Order, OrderEvent, User
from app.schemas import SupportRequest
from app.security.auth import get_current_user, require_order_access
from app.services.eta import estimate_eta, haversine_km
from app.services.redis_service import get_redis

router = APIRouter(prefix="/api/support", tags=["support"])


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_order_status(db: Session, order_id: str) -> dict | None:
    order = db.get(Order, order_id)
    if order is None:
        return None
    return {"status": order.status, "assigned_rider_id": order.assigned_rider_id,
            "payment_status": order.payment_status, "created_at": order.created_at.isoformat()}


def get_rider_location(rider_id: str | None) -> dict | None:
    if not rider_id:
        return None
    try:
        data = get_redis().hgetall(f"tomatox:rider:{rider_id}")
        if not data:
            return None
        return {"lat": float(data["lat"]), "lng": float(data["lng"]),
                "heading": float(data.get("heading", 0)),
                "speed": float(data.get("speed", 0)),
                "last_seen": data.get("last_seen")}
    except Exception:
        return None


def get_order_events(db: Session, order_id: str) -> list[dict]:
    events = db.query(OrderEvent).filter(OrderEvent.order_id == order_id).order_by(OrderEvent.created_at).all()
    return [{"type": event.event_type, "details": event.details, "created_at": event.created_at.isoformat()}
            for event in events]


def calculate_order_delay(db: Session, order_id: str) -> dict:
    order = db.get(Order, order_id)
    if order is None:
        return {"delayed": False, "reason": "missing_order", "delay_minutes": None}
    now = datetime.now(timezone.utc)
    age = (now - _as_utc(order.created_at)).total_seconds() / 60
    if age < 15:
        return {"delayed": False, "reason": None, "delay_minutes": round(age, 1)}
    if order.payment_status != "SUCCEEDED":
        return {"delayed": True, "reason": "payment_delay", "delay_minutes": round(age, 1)}
    if order.status in {"PLACED", "ACCEPTED"}:
        return {"delayed": True, "reason": "restaurant_preparation_delay", "delay_minutes": round(age, 1)}
    if order.status == "READY" and not order.assigned_rider_id:
        return {"delayed": True, "reason": "rider_assignment_delay", "delay_minutes": round(age, 1)}
    location = get_rider_location(order.assigned_rider_id)
    if location is None:
        return {"delayed": True, "reason": "missing_gps_updates", "delay_minutes": round(age, 1)}
    return {"delayed": True, "reason": "rider_travel_delay", "delay_minutes": round(age, 1)}


@router.post("/ask")
def ask_support(payload: SupportRequest, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    order = db.get(Order, payload.order_id)
    if order is None:
        return {"answer": "I cannot find that order, so I cannot report its status or ETA.",
                "grounded": True, "delay": {"reason": "missing_order"}}
    require_order_access(order, user)
    status = get_order_status(db, payload.order_id)
    location = get_rider_location(order.assigned_rider_id)
    events = get_order_events(db, payload.order_id)
    delay = calculate_order_delay(db, payload.order_id)
    question = payload.question.lower()
    if "where" in question or "status" in question:
        if location:
            answer = f"The order is {status['status']}. The rider is at latitude {location['lat']:.5f}, longitude {location['lng']:.5f}."
        else:
            answer = f"The order is {status['status']}. Rider GPS location is currently unavailable."
    elif "late" in question or "delay" in question:
        answer = f"The order is currently {status['status']}. Delay classification: {delay['reason'] or 'not delayed'}."
    elif "eta" in question or "long" in question:
        if location:
            customer = db.get(Customer, order.customer_id)
            if customer and customer.lat is not None and customer.lng is not None:
                distance = haversine_km(location["lat"], location["lng"], customer.lat, customer.lng)
                eta = estimate_eta(distance, location.get("speed", 25) or 25)
                answer = f"The straight-line estimate is {eta['estimated_travel_minutes']} minutes, covering {eta['estimated_distance_km']} km. This is not a road-traffic ETA."
            else:
                answer = "A delivery ETA is unavailable because the customer's delivery coordinates are missing."
        else:
            answer = "A delivery ETA is unavailable because rider GPS location is missing."
    else:
        answer = f"The order status is {status['status']}. Available rider GPS information: {'available' if location else 'unavailable'}."
    return {"answer": answer, "order_status": status, "rider_location": location,
            "events": events, "delay": delay, "grounded": True}
