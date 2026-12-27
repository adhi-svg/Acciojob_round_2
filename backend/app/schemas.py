from pydantic import BaseModel, Field
from typing import Literal


class ErrorResponse(BaseModel):
    error: str
    detail: str


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    role: Literal["customer", "restaurant", "rider", "admin"] = "customer"
    capacity: int = Field(default=1, ge=1, le=50)
    lat: float | None = None
    lng: float | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    role: str


class OrderItemRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    quantity: int = Field(ge=1, le=100)
    price: float = Field(gt=0)


class CreateOrderRequest(BaseModel):
    restaurant_id: str
    items: list[OrderItemRequest] = Field(min_length=1)
    delivery_lat: float = Field(ge=-90, le=90)
    delivery_lng: float = Field(ge=-180, le=180)


class StatusRequest(BaseModel):
    status: str


class LocationRequest(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    heading: float = Field(ge=0, lt=360)
    speed: float = Field(ge=0)


class EvalRequest(BaseModel):
    riders: int = Field(ge=1, le=1000)
    restaurants: int = Field(ge=1, le=100)
    customers: int = Field(ge=1, le=1000)
    near: dict
    rider_capacity: int = Field(ge=1, le=50)


class SupportRequest(BaseModel):
    order_id: str
    question: str = Field(min_length=1, max_length=1000)
