from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.core.config import get_settings
from app.models import Assignment, Order, Outbox, Restaurant, Rider, RiderOffer
from app.services.redis_service import get_redis, publish_order_event
from app.workers.celery_app import celery_app


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@celery_app.task(
    name="app.workers.dispatch.dispatch_pending",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=30,
    retry_jitter=True,
    max_retries=5,
)
def dispatch_pending(self) -> dict:
    db: Session = SessionLocal()
    try:
        outboxes = db.query(Outbox).filter(
            Outbox.published.is_(False),
        ).limit(500).all()
        processed = 0
        for outbox in outboxes:
            dispatch_order(outbox.order_id)
            processed += 1
        return {"processed": processed}
    finally:
        db.close()


def dispatch_order(order_id: str) -> dict:
    db: Session = SessionLocal()
    try:
        order = db.query(Order).filter(Order.id == order_id).first()
        if order is None or order.status != "READY" or order.assigned_rider_id:
            outbox = db.query(Outbox).filter(Outbox.order_id == order_id).first()
            if outbox:
                outbox.published = True
                db.commit()
            return {"status": "skipped"}
        redis = get_redis()
        restaurant = db.get(Restaurant, order.restaurant_id)
        center_lng = restaurant.lng if restaurant else 76.9558
        center_lat = restaurant.lat if restaurant else 11.0168
        candidates = redis.geosearch(
            "tomatox:riders:geo",
            longitude=center_lng,
            latitude=center_lat,
            radius=100,
            unit="km",
            sort="ASC",
            count=100,
        )

        now = datetime.now(timezone.utc)
        for rider_id in candidates:
            # Lock the rider before the order, matching offer acceptance lock order.
            rider = db.query(Rider).filter(Rider.id == rider_id).with_for_update().first()
            if rider is None:
                continue
            if not rider.available:
                db.commit()
                continue
            offline_cutoff = now.timestamp() - get_settings().rider_offline_seconds
            last_seen = redis.zscore("tomatox:riders:last_seen", rider_id)
            if last_seen is None or float(last_seen) < offline_cutoff:
                rider.available = False
                db.commit()
                continue
            order = db.query(Order).filter(Order.id == order_id).with_for_update().first()
            if order is None or order.status != "READY" or order.assigned_rider_id:
                db.commit()
                return {"status": "already_assigned"}

            pending_offer = db.query(RiderOffer).filter(
                RiderOffer.order_id == order_id,
                RiderOffer.status == "PENDING",
            ).with_for_update().first()
            if pending_offer:
                if _as_utc(pending_offer.expires_at) > now:
                    outbox = db.query(Outbox).filter(Outbox.order_id == order_id).first()
                    if outbox:
                        outbox.published = True
                    db.commit()
                    return {
                        "status": "offer_sent",
                        "offer_id": pending_offer.id,
                        "rider_id": pending_offer.rider_id,
                    }
                pending_offer.status = "EXPIRED"
                db.flush()

            pending_reservations = db.query(RiderOffer).filter(
                RiderOffer.rider_id == rider_id,
                RiderOffer.status == "PENDING",
                RiderOffer.expires_at > now,
            ).count()
            if rider.active_order_count + pending_reservations >= rider.capacity:
                db.commit()
                continue

            existing = db.query(RiderOffer).filter(
                RiderOffer.order_id == order_id,
                RiderOffer.rider_id == rider_id,
                RiderOffer.status.in_(["ACCEPTED", "REJECTED", "EXPIRED"]),
            ).first()
            if existing:
                db.commit()
                continue
            assigned = db.query(Assignment).filter(
                Assignment.order_id == order_id,
                Assignment.status == "ACTIVE",
            ).first()
            if assigned:
                outbox = db.query(Outbox).filter(Outbox.order_id == order_id).first()
                if outbox:
                    outbox.published = True
                    db.commit()
                return {"status": "already_assigned"}
            offer = RiderOffer(
                id=f"offer_{uuid4().hex[:12]}",
                order_id=order_id,
                rider_id=rider_id,
                status="PENDING",
                expires_at=now + timedelta(seconds=get_settings().offer_ttl_seconds),
            )
            db.add(offer)
            db.commit()
            outbox = db.query(Outbox).filter(Outbox.order_id == order_id).first()
            if outbox:
                outbox.published = True
                db.commit()
            publish_order_event(order_id, {
                "type": "offer_created",
                "offer_id": offer.id,
                "rider_id": rider_id,
            })
            return {"status": "offer_sent", "offer_id": offer.id, "rider_id": rider_id}
        publish_order_event(order_id, {"type": "assignment", "status": "NO_RIDER"})
        return {"status": "no_rider"}
    finally:
        db.close()


@celery_app.task(
    name="app.workers.dispatch.dispatch_order",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=30,
    retry_jitter=True,
    max_retries=5,
)
def dispatch_order_task(self, order_id: str, submitted_at: float | None = None) -> dict:
    started_at = datetime.now(timezone.utc).timestamp()
    return {
        **dispatch_order(order_id),
        "retry_count": self.request.retries,
        "queue_latency_ms": None if submitted_at is None else max(0, (started_at - submitted_at) * 1000),
    }


@celery_app.task(
    name="app.workers.dispatch.expire_offers",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=30,
    retry_jitter=True,
    max_retries=5,
)
def expire_offers(self) -> dict:
    db: Session = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        expired = db.query(RiderOffer).filter(
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at <= now,
        ).with_for_update(skip_locked=True).all()
        affected_orders: set[str] = set()
        for offer in expired:
            offer.status = "EXPIRED"
            affected_orders.add(offer.order_id)
            publish_order_event(offer.order_id, {
                "type": "offer_expired",
                "offer_id": offer.id,
                "rider_id": offer.rider_id,
            })
        if affected_orders:
            db.query(Outbox).filter(Outbox.order_id.in_(affected_orders)).update(
                {"published": False},
                synchronize_session=False,
            )
            db.commit()
            for order_id in affected_orders:
                dispatch_order(order_id)
        return {"expired": len(expired), "fallback_dispatched": len(affected_orders)}
    finally:
        db.close()
