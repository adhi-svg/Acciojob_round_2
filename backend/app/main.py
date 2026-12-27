from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from kombu.exceptions import OperationalError

from app.database import Base, engine, get_db
from fastapi import Depends
from sqlalchemy.orm import Session
from app.models import Assignment, Order, Rider
from app.security.auth import require_role
from app.models import User
from app.api.auth import router as auth_router
from app.api.orders import router as orders_router
from app.api.payments import router as payments_router
from app.api.riders import router as riders_router
from app.api.support import router as support_router
from app.api.tracking import router as tracking_router
from app.api.eval import router as eval_router
from app.core.config import get_settings
from app.services.redis_service import get_redis
from app.workers.celery_app import celery_app
from sqlalchemy import text
from redis.exceptions import RedisError
from uuid import uuid4

app = FastAPI(title="TomatoX Dispatch API", version="1.0.0")
cors_origins = get_settings().cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if cors_origins.strip() == "*" else [
        origin.strip() for origin in cors_origins.split(",") if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(status_code=exc.status_code, content={"error": "http_error", "detail": detail})


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health():
    db_status = "ok"
    redis_status = "ok"
    celery_status = "ok"
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        db_status = f"unavailable: {type(exc).__name__}"
    try:
        redis = get_redis()
        redis.ping()
        redis.geosearch(
            "tomatox:health:geo-probe",
            longitude=0,
            latitude=0,
            radius=1,
            unit="km",
            count=1,
        )
        probe_key = f"tomatox:health:stream-probe:{uuid4().hex}"
        try:
            redis.xadd(probe_key, {"probe": "1"})
        finally:
            redis.delete(probe_key)
    except RedisError as exc:
        redis_status = f"unavailable: {type(exc).__name__}"
    try:
        workers = celery_app.control.inspect(timeout=1).ping()
        if not workers:
            celery_status = "unavailable: no workers"
    except (OperationalError, RedisError) as exc:
        celery_status = f"unavailable: {type(exc).__name__}"
    status = "ok" if db_status == "ok" and redis_status == "ok" and celery_status == "ok" else "degraded"
    return {
        "status": status,
        "service": "TomatoX",
        "database": db_status,
        "redis": redis_status,
        "celery": celery_status,
    }


@app.get("/api/admin/stats")
def admin_stats(db: Session = Depends(get_db), user: User = Depends(require_role("admin"))):
    total = db.query(Order).count()
    active = db.query(Order).filter(Order.status.notin_(["DELIVERED", "CANCELLED"])).count()
    completed = db.query(Order).filter(Order.status == "DELIVERED").count()
    riders = db.query(Rider).all()
    available = sum(1 for rider in riders if rider.available)
    busy = sum(1 for rider in riders if rider.active_order_count > 0)
    pending = db.query(Assignment).filter(Assignment.status == "ACTIVE").count()
    return {
        "total_orders": total,
        "active_orders": active,
        "completed_orders": completed,
        "available_riders": available,
        "busy_riders": busy,
        "pending_assignments": pending,
    }


app.include_router(auth_router)
app.include_router(orders_router)
app.include_router(payments_router)
app.include_router(riders_router)
app.include_router(support_router)
app.include_router(tracking_router)
app.include_router(eval_router)
