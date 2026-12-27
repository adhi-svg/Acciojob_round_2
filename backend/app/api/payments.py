import hashlib
import hmac
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.database import get_db
from app.models import Order, Payment, PaymentEvent, Outbox
from app.services.redis_service import publish_order_event

router = APIRouter(prefix="/api/payments", tags=["payments"])


@router.post("/webhook")
async def payment_webhook(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    signature = request.headers.get("x-signature")
    if not signature:
        raise HTTPException(status_code=401, detail="Missing X-Signature")
    try:
        parts = dict(part.split("=", 1) for part in signature.split(","))
        timestamp = int(parts["t"])
        supplied = parts["v1"]
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid signature format") from exc
    if abs(int(time.time()) - timestamp) > 300:
        raise HTTPException(status_code=401, detail="Expired webhook timestamp")
    secret = get_settings().webhook_secret
    if not secret:
        raise HTTPException(status_code=500, detail="Webhook secret is not configured")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    payload = await request.json()
    event_id = payload.get("id")
    event_type = payload.get("type")
    data = payload.get("data") or {}
    order_id = data.get("order_id")
    amount = data.get("amount")
    if not event_id or not order_id or amount is None:
        raise HTTPException(status_code=400, detail="Malformed webhook payload")
    existing_event = db.get(PaymentEvent, event_id)
    if existing_event:
        return {"received": True, "idempotent": True}
    order = db.query(Order).filter(Order.id == order_id).with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if abs(float(amount) - float(order.total)) > 0.001:
        raise HTTPException(status_code=400, detail="Payment amount does not match order total")
    if event_type != "payment.succeeded":
        db.add(PaymentEvent(id=event_id, order_id=order_id, event_type=event_type, payload=payload))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {"received": True, "idempotent": True}
        return {"received": True, "status": "ignored"}
    payment = db.query(Payment).filter(Payment.order_id == order_id).with_for_update().first()
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment record not found")
    payment.status = "SUCCEEDED"
    order.payment_status = "SUCCEEDED"
    db.add(PaymentEvent(id=event_id, order_id=order_id, event_type=event_type, payload=payload))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"received": True, "idempotent": True}
    publish_order_event(order_id, {"type": "payment_status", "status": "SUCCEEDED"})
    return {"received": True, "status": "SUCCEEDED", "order_id": order_id}
