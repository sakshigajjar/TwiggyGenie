"""ORM models.

Importing this package imports every model, which is what registers them on
`Base.metadata`. Alembic's autogenerate and the test fixtures both rely on
that, so import from here rather than from the individual modules.
"""

from app.models.base import Base
from app.models.cart import Cart, CartItem, CartShare
from app.models.catalog import Dish, Restaurant
from app.models.order import (
    BudgetAcknowledgement,
    Order,
    OrderConfirmation,
    OrderEvent,
    OrderItem,
)
from app.models.user import ApiToken, User

__all__ = [
    "ApiToken",
    "BudgetAcknowledgement",
    "Base",
    "Cart",
    "CartItem",
    "CartShare",
    "Dish",
    "Order",
    "OrderConfirmation",
    "OrderEvent",
    "OrderItem",
    "Restaurant",
    "User",
]
