from decimal import Decimal
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Assignment, Customer, Order, OrderItem, OrderEvent, Outbox, Restaurant, Rider, User, Payment
from app.schemas import CreateOrderRequest, StatusRequest
from app.security.auth import get_current_user, require_order_access
from app.services.redis_service import publish_order_event

router = APIRouter(prefix="/api/orders", tags=["orders"])

TRANSITIONS = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED", "CANCELLED"},
}


@router.get("")
def list_orders(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = db.query(Order)
    if user.role == "customer":
        query = query.filter(Order.customer_id == user.id)
    elif user.role == "restaurant":
        query = query.filter(Order.restaurant_id == user.id)
    elif user.role != "admin":
        raise HTTPException(status_code=403, detail="Insufficient role permissions")
    orders = query.order_by(Order.created_at.desc()).limit(500).all()
    return [
        {
            "id": order.id,
            "status": order.status,
            "total": float(order.total),
            "customer_id": order.customer_id,
            "restaurant_id": order.restaurant_id,
            "assigned_rider_id": order.assigned_rider_id,
            "payment_status": order.payment_status,
            "created_at": order.created_at.isoformat(),
        }
        for order in orders
    ]


@router.post("", status_code=201)
def create_order(
    payload: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Only customers can create orders")
    customer = db.get(Customer, user.id)
    if customer is None:
        raise HTTPException(status_code=403, detail="Customer profile is missing")
    if db.get(Restaurant, payload.restaurant_id) is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    if idempotency_key:
        existing = db.query(Order).filter(
            Order.customer_id == user.id,
            Order.idempotency_key == idempotency_key,
        ).first()
        if existing:
            return {"id": existing.id, "status": existing.status, "total": float(existing.total)}

    total = sum(Decimal(str(item.price)) * item.quantity for item in payload.items)
    order_id = f"order_{uuid4().hex[:12]}"
    order = Order(
        id=order_id,
        customer_id=user.id,
        restaurant_id=payload.restaurant_id,
        status="PLACED",
        subtotal=total,
        total=total,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    db.flush()
    db.add(Payment(id=f"payment_{uuid4().hex[:12]}", order_id=order_id, amount=total, status="PENDING"))
    for item in payload.items:
        db.add(OrderItem(order_id=order_id, name=item.name, unit_price=item.price, quantity=item.quantity))
    db.add(OrderEvent(order_id=order_id, event_type="ORDER_PLACED", details="Order created"))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Duplicate idempotency key") from exc
    return {"id": order_id, "status": "PLACED", "total": float(total)}


@router.get("/{order_id}")
def get_order(order_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    require_order_access(order, user)
    items = db.query(OrderItem).filter(OrderItem.order_id == order_id).all()
    payment = db.query(Payment).filter(Payment.order_id == order_id).first()
    return {
        "id": order.id,
        "status": order.status,
        "total": float(order.total),
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "payment_status": order.payment_status,
        "assigned_rider_id": order.assigned_rider_id,
        "items": [{"name": i.name, "quantity": i.quantity, "unit_price": float(i.unit_price)} for i in items],
        "payment": None if payment is None else {"status": payment.status, "amount": float(payment.amount)},
    }


@router.post("/{order_id}/status")
def update_status(
    order_id: str,
    payload: StatusRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = db.query(Order).filter(Order.id == order_id).with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    requested = payload.status.upper()
    if user.role == "restaurant" and order.restaurant_id != user.id:
        raise HTTPException(status_code=403, detail="Order belongs to another restaurant")
    if user.role not in {"restaurant", "rider", "admin"}:
        raise HTTPException(status_code=403, detail="Only restaurant, rider, or admin users can update status")
    if user.role == "rider" and order.assigned_rider_id != user.id:
        raise HTTPException(status_code=403, detail="Only the assigned rider can update this order")
    if requested == "ACCEPTED" and order.payment_status != "SUCCEEDED":
        raise HTTPException(status_code=409, detail="Order cannot be accepted before successful payment")
    if requested not in TRANSITIONS.get(order.status, set()):
        raise HTTPException(status_code=409, detail=f"Illegal transition: {order.status} -> {requested}")
    order.status = requested
    order.updated_at = order.updated_at
    db.add(OrderEvent(order_id=order_id, event_type=f"ORDER_{requested}", details=f"Status changed to {requested}"))
    if requested == "READY":
        db.add(Outbox(id=f"dispatch_{uuid4().hex[:12]}", order_id=order_id, published=False))
        db.flush()
    if requested == "DELIVERED" and order.assigned_rider_id:
        rider = db.query(Rider).filter(Rider.id == order.assigned_rider_id).with_for_update().first()
        if rider and rider.active_order_count > 0:
            rider.active_order_count -= 1
        assignment = db.query(Assignment).filter(
            Assignment.order_id == order_id,
            Assignment.status == "ACTIVE",
        ).first()
        if assignment:
            assignment.status = "COMPLETED"
            assignment.released_at = order.updated_at
    db.commit()
    publish_order_event(order_id, {"type": "order_status", "status": order.status})
    return {"id": order.id, "status": order.status, "total": float(order.total)}
