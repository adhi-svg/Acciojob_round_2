from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.database import get_db
from app.models import Assignment, Order, Outbox, Restaurant, Rider, RiderOffer, User
from app.schemas import LocationRequest
from app.security.auth import get_current_user, require_role
from app.services.redis_service import get_redis, publish_order_event

router = APIRouter(prefix="/api/riders", tags=["riders"])


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _require_rider(user: User, rider_id: str):
    if user.role != "rider" or user.id != rider_id:
        raise HTTPException(status_code=403, detail="Only the authenticated rider can access this resource")


@router.get("/live")
def live_dispatch_data(
    db: Session = Depends(get_db),
    user: User = Depends(require_role("admin")),
):
    redis = get_redis()
    riders = []
    try:
        for rider in db.query(Rider).all():
            location = redis.hgetall(f"tomatox:rider:{rider.id}")
            try:
                lat = float(location["lat"]) if "lat" in location else None
                lng = float(location["lng"]) if "lng" in location else None
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=503, detail="Invalid rider location data") from exc
            riders.append({
                "id": rider.id,
                "name": rider.name,
                "capacity": rider.capacity,
                "active_order_count": rider.active_order_count,
                "available": rider.available,
                "lat": lat,
                "lng": lng,
            })
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Live rider locations are unavailable") from exc
    restaurants = [
        {"id": restaurant.id, "name": restaurant.name, "lat": restaurant.lat, "lng": restaurant.lng}
        for restaurant in db.query(Restaurant).all()
    ]
    return {"riders": riders, "restaurants": restaurants}


@router.post("/{rider_id}/location")
def update_location(
    rider_id: str,
    payload: LocationRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_rider(user, rider_id)
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found")
    now = datetime.now(timezone.utc)
    redis = get_redis()
    redis.geoadd("tomatox:riders:geo", (payload.lng, payload.lat, rider_id))
    redis.hset(f"tomatox:rider:{rider_id}", mapping={
        "lat": payload.lat,
        "lng": payload.lng,
        "heading": payload.heading,
        "speed": payload.speed,
        "last_seen": now.isoformat(),
    })
    redis.zadd("tomatox:riders:last_seen", {rider_id: now.timestamp()})
    if not rider.available or rider.last_seen_at is None:
        rider.last_seen_at = now
        rider.available = True
        db.commit()
    for assignment in db.query(Assignment).filter(
        Assignment.rider_id == rider_id,
        Assignment.status == "ACTIVE",
    ).all():
        publish_order_event(assignment.order_id, {
            "type": "rider_location",
            "rider_id": rider_id,
            "lat": str(payload.lat),
            "lng": str(payload.lng),
            "heading": str(payload.heading),
        })
    return {"ok": True, "rider_id": rider_id, "last_seen": now.isoformat()}


@router.get("/{rider_id}/offers")
def get_offers(
    rider_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_rider(user, rider_id)
    now = datetime.now(timezone.utc)
    expired_orders = {
        order_id
        for (order_id,) in db.query(RiderOffer.order_id).filter(
            RiderOffer.rider_id == rider_id,
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at <= now,
        ).all()
    }
    db.query(RiderOffer).filter(
        RiderOffer.rider_id == rider_id,
        RiderOffer.status == "PENDING",
        RiderOffer.expires_at <= now,
    ).update({"status": "EXPIRED"}, synchronize_session=False)
    if expired_orders:
        db.query(Outbox).filter(Outbox.order_id.in_(expired_orders)).update(
            {"published": False},
            synchronize_session=False,
        )
    db.commit()
    offers = db.query(RiderOffer).filter(
        RiderOffer.rider_id == rider_id,
        RiderOffer.status == "PENDING",
        RiderOffer.expires_at > now,
    ).all()
    return {"offers": [{"offer_id": offer.id, "order_id": offer.order_id} for offer in offers]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
def accept_offer(
    rider_id: str,
    offer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_rider(user, rider_id)
    now = datetime.now(timezone.utc)
    offer_ref = db.get(RiderOffer, offer_id)
    if offer_ref is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    rider = db.query(Rider).filter(Rider.id == rider_id).with_for_update().first()
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found")
    order = db.query(Order).filter(Order.id == offer_ref.order_id).with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    offer = db.query(RiderOffer).filter(RiderOffer.id == offer_id).with_for_update().first()
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.rider_id != rider_id:
        raise HTTPException(status_code=403, detail="Offer belongs to another rider")
    if offer.status != "PENDING":
        raise HTTPException(status_code=409, detail=f"Offer is {offer.status.lower()}")
    if _as_utc(offer.expires_at) <= now:
        offer.status = "EXPIRED"
        outbox = db.query(Outbox).filter(Outbox.order_id == offer.order_id).first()
        if outbox:
            outbox.published = False
        db.commit()
        raise HTTPException(status_code=410, detail="Offer has expired")
    if order.status != "READY":
        raise HTTPException(status_code=409, detail="Order is not available for assignment")
    if not rider.available:
        raise HTTPException(status_code=409, detail="Rider is unavailable")
    last_seen = get_redis().zscore("tomatox:riders:last_seen", rider_id)
    if last_seen is None or float(last_seen) < now.timestamp() - get_settings().rider_offline_seconds:
        if rider.available:
            rider.available = False
            db.commit()
        raise HTTPException(status_code=409, detail="Rider is offline")
    pending_reservations = db.query(RiderOffer).filter(
        RiderOffer.rider_id == rider_id,
        RiderOffer.status == "PENDING",
        RiderOffer.expires_at > now,
    ).count()
    if rider.active_order_count + pending_reservations > rider.capacity:
        raise HTTPException(status_code=409, detail="Rider has reached carrying capacity")
    if order.assigned_rider_id is not None:
        raise HTTPException(status_code=409, detail="Order is already assigned")
    existing = db.query(Assignment).filter(
        Assignment.order_id == order.id,
        Assignment.status == "ACTIVE",
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Order is already assigned")

    offer.status = "ACCEPTED"
    order.assigned_rider_id = rider_id
    rider.active_order_count += 1
    db.add(Assignment(order_id=order.id, rider_id=rider_id, status="ACTIVE"))
    db.commit()
    outbox = db.query(Outbox).filter(Outbox.order_id == order.id).first()
    if outbox:
        outbox.published = True
        db.commit()
    publish_order_event(order.id, {"type": "assignment", "rider_id": rider_id, "status": "ASSIGNED"})
    return {"accepted": True, "offer_id": offer_id, "order_id": order.id, "rider_id": rider_id}


@router.post("/{rider_id}/offers/{offer_id}/reject")
def reject_offer(
    rider_id: str,
    offer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_rider(user, rider_id)
    offer_ref = db.get(RiderOffer, offer_id)
    if offer_ref is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    rider = db.query(Rider).filter(Rider.id == rider_id).with_for_update().first()
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found")
    order = db.query(Order).filter(Order.id == offer_ref.order_id).with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    offer = db.query(RiderOffer).filter(RiderOffer.id == offer_id).with_for_update().first()
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.rider_id != rider_id:
        raise HTTPException(status_code=403, detail="Offer belongs to another rider")
    if offer.status != "PENDING":
        raise HTTPException(status_code=409, detail=f"Offer is {offer.status.lower()}")
    if _as_utc(offer.expires_at) <= datetime.now(timezone.utc):
        offer.status = "EXPIRED"
        outbox = db.query(Outbox).filter(Outbox.order_id == offer.order_id).first()
        if outbox:
            outbox.published = False
        db.commit()
        raise HTTPException(status_code=410, detail="Offer has expired")
    offer.status = "REJECTED"
    outbox = db.query(Outbox).filter(Outbox.order_id == offer.order_id).first()
    if outbox:
        outbox.published = False
    db.commit()
    return {"rejected": True, "offer_id": offer_id}
