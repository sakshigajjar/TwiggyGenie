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


class CartShare(Base):
    """A shareable link that lets friends add to one cart.

    Bonus: group orders. The host shares a code; anyone holding it can add
    items to the host's cart, and the host alone can place the order.

    Two deliberate asymmetries:

    * **Guests add, the host orders.** A guest cannot `preview_order` or
      `place_order` — those stay bound to the cart's owner, so nobody can
      spend someone else's money by following a link.
    * **The host's profile governs the whole cart.** Every addition is
      checked against the *owner's* diet and allergens, because the order is
      delivered to the owner's address and paid on the owner's account. A
      guest cannot add peanuts to a peanut-allergic host's cart, which is
      exactly the hole a shared link would otherwise open.
    """

    __tablename__ = "cart_shares"

    #: The code that appears in the URL. Random, so a link cannot be guessed.
    code: Mapped[str] = mapped_column(String(22), primary_key=True)

    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = created_at_column()

    #: Null means open. Closed when the order is placed, so a stale link in a
    #: group chat cannot add items to a cart that has already been ordered.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
