"""Carts.

One open cart per user, held in Postgres rather than in memory. The server runs
on serverless functions, so two calls from the same MCP client routinely land
on different instances; an in-process cart would vanish between `add_to_cart`
and `view_cart`.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, uuid_pk


class Cart(Base):
    __tablename__ = "carts"

    id: Mapped[uuid.UUID] = uuid_pk()

    #: Unique: a user has exactly one open cart. Enforcing it here means
    #: `get_or_create` cannot race two carts into existence on two instances.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )

    #: Set by the first item added, cleared when the cart empties. This is what
    #: makes guardrail G6 (one cart, one restaurant) a constraint rather than a
    #: convention, and it is what an order's ETA is measured from.
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"), nullable=True)

    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", lazy="selectin"
    )


class CartItem(Base):
    __tablename__ = "cart_items"

    id: Mapped[uuid.UUID] = uuid_pk()
    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), nullable=False)

    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    #: Price captured when the dish was added, in whole rupees. The cart total
    #: is computed from this, not from a join to `dishes`, so a preview and the
    #: order it becomes agree even if the catalogue is reseeded in between.
    unit_price: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Denormalised for the same reason: an order must be able to show what the
    #: user actually agreed to buy.
    dish_name: Mapped[str] = mapped_column(String(128), nullable=False)

    cart: Mapped[Cart] = relationship(back_populates="items")

    __table_args__ = (
        # Adding the same dish twice bumps the quantity instead of creating a
        # second row, which keeps the cart fingerprint (D3) stable and
        # canonical.
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
    )
