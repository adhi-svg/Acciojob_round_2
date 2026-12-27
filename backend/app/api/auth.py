import hmac
from uuid import uuid4
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database import get_db
from app.models import Customer, Restaurant, Rider, User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse
from app.security.auth import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["authentication"])


@router.post("/register", response_model=TokenResponse)
def register(
    payload: RegisterRequest,
    admin_registration_token: str | None = Header(default=None, alias="X-Admin-Registration-Token"),
    db: Session = Depends(get_db),
):
    if payload.role == "admin":
        settings = get_settings()
        expected_token = settings.admin_registration_token
        if (
            settings.environment.strip().lower() == "production"
            or not settings.enable_admin_registration
            or not expected_token
            or not admin_registration_token
            or not hmac.compare_digest(admin_registration_token, expected_token)
        ):
            raise HTTPException(status_code=403, detail="Admin registration is disabled or unauthorized")
    existing = db.query(User).filter(User.email == payload.email.lower()).first()
    if existing:
        raise HTTPException(status_code=409, detail="Email is already registered")
    user_id = f"{payload.role}_{uuid4().hex[:12]}"
    user = User(
        id=user_id,
        name=payload.name,
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.flush()
    if payload.role == "customer":
        db.add(Customer(id=user_id, lat=payload.lat, lng=payload.lng))
    elif payload.role == "restaurant":
        db.add(Restaurant(id=user_id, name=payload.name, lat=payload.lat or 11.0168, lng=payload.lng or 76.9558))
    elif payload.role == "rider":
        db.add(Rider(id=user_id, name=payload.name, capacity=payload.capacity))
    db.commit()
    return TokenResponse(
        access_token=create_access_token(user_id, payload.role),
        user_id=user_id,
        role=payload.role,
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email.lower()).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return TokenResponse(
        access_token=create_access_token(user.id, user.role),
        user_id=user.id,
        role=user.role,
    )
