"""Request and response shapes for the REST API.

Reuses the views in `app/schemas/tools.py` wherever a shape already exists —
a cart is a cart whether it leaves over MCP or over HTTP, and defining it
twice is how the two surfaces drift apart.
"""

from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field

from app.schemas.enums import Diet
from app.schemas.tools import CartView, DishView, OrderView, RestaurantView


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, description="At least 8 characters")
    diet: Diet = Diet.NONVEG
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int | None = Field(default=None, ge=0)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    """Deliberately a different shape from the eval contract's `{"token": ...}`.

    That one is quoted in the brief and must stay exactly as it is; this one
    is ours, so it can carry what a UI actually needs.
    """

    token: str
    user: ProfileResponse


class ProfileResponse(BaseModel):
    id: str
    email: str | None
    diet: Diet
    allergens: list[str]
    default_budget: int | None
    city: str
    address: str
    lat: float
    lng: float


class ProfileUpdate(BaseModel):
    """Every field optional: a PATCH that only changes the diet should not
    require the caller to resend their address."""

    diet: Diet | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, ge=0)
    city: str | None = None
    address: str | None = None


class RestaurantListResponse(BaseModel):
    restaurants: list[RestaurantView]
    note: str | None = None


class MenuResponse(BaseModel):
    restaurant: RestaurantView
    dishes: list[DishView]


class AddItemRequest(BaseModel):
    dish_id: str = Field(pattern=r"^[Dd]\d{4}$")
    quantity: int = Field(default=1, ge=1, le=20)
    mode: str = Field(default="add", pattern="^(add|set)$")


class CartResponse(BaseModel):
    cart: CartView
    warning: str | None = None


class PreviewRequest(BaseModel):
    acknowledge_budget: bool = False


class PreviewResponse(BaseModel):
    confirmation_id: str
    expires_at: str
    cart: CartView
    requires_high_value_confirm: bool = False
    warnings: list[str] = Field(default_factory=list)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    high_value_ack: bool = False


class OrderResponse(BaseModel):
    order: OrderView


class OrderListResponse(BaseModel):
    orders: list[OrderView]


# Resolve the forward reference used by TokenResponse.
TokenResponse.model_rebuild()
