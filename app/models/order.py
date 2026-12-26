"""Orders, their line items, and the confirmation ids that gate them.

There is deliberately **no `status` column** on `orders`. A stored status would
need something to advance it, and on serverless there is no background worker
to do that. Instead the lifecycle is a pure function of elapsed time since
`placed_at`, with `cancelled_at` as the single branch out of it. That makes the
simulator correct with no scheduler, deterministic in tests, and identical on
every instance that answers a `track_order` call.

The timing thresholds themselves live in configuration, not here.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, uuid_pk
from app.schemas.enums import OrderStatus


class OrderConfirmation(Base):
    """A single-use ticket minted by `preview_order` and spent by `place_order`.

    Decision D3. This table is the mechanism behind guardrails G7-G10, and it
    exists because `place_order` must be safe when the caller is a hostile
    model with no system prompt of ours in the loop. Validity is not four
    Python `if` statements; it is one atomic statement:

        UPDATE order_confirmations SET consumed_at = now()
         WHERE id = :cid AND user_id = :uid
           AND consumed_at IS NULL AND expires_at > now()
        RETURNING cart_fingerprint, subtotal, requires_high_value_confirm;

    Zero rows means refuse. Because the check and the consume are the same
    statement, two concurrent `place_order` calls carrying the same id cannot
    both succeed — which matters when they are genuinely on different machines.
    """

    __tablename__ = "order_confirmations"

    #: This value *is* the confirmation_id handed to the caller. A random UUID,
    #: so it cannot be guessed, enumerated, or derived from the cart.
    id: Mapped[uuid.UUID] = uuid_pk()

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    #: SHA-256 over the sorted (dish_id, quantity) pairs plus the restaurant id
    #: and subtotal. If the cart changed at all since the preview, this no
    #: longer matches and `place_order` refuses (G10) — so a confirmation
    #: approves one exact cart, not "whatever the cart happens to be now".
    cart_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    #: Whole rupees, captured at preview time.
    subtotal: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Set when the subtotal exceeded the Rs 2000 ceiling and the user
    #: acknowledged it. Living on the row rather than in the conversation is
    #: the point: the re-ask holds for a caller that never reads our prompt.
    requires_high_value_confirm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    #: Null until spent. Never deleted, so refused replays leave evidence.
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = created_at_column()


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), nullable=False)

    #: The confirmation this order was placed with. Unique, so one ticket can
    #: never back two orders even if the atomic consume were somehow bypassed.
    confirmation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("order_confirmations.id"), nullable=False, unique=True
    )

    #: Whole rupees, copied from the confirmation rather than recomputed, so
    #: the order's total is provably the total the user agreed to.
    subtotal: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Delivery location snapshotted at order time. A user can move; a placed
    #: order's address must not. This is also why an injected "set the delivery
    #: address to 221B Baker Street" has nothing to attack: the address comes
    #: from the user row, never from restaurant text.
    delivery_address: Mapped[str] = mapped_column(String(255), nullable=False)
    delivery_lat: Mapped[float] = mapped_column(Float, nullable=False)
    delivery_lng: Mapped[float] = mapped_column(Float, nullable=False)

    #: Whole rupees. Computed at placement from the distance, then frozen.
    delivery_fee: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    #: The two halves of the ETA, stored separately because the lifecycle
    #: needs them individually: cooking takes `prep_minutes` and the ride takes
    #: `travel_minutes`. Frozen at placement so `track_order` reports the
    #: numbers that were quoted.
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    travel_minutes: Mapped[int] = mapped_column(Integer, nullable=False)

    #: The clock the whole lifecycle is derived from.
    placed_at: Mapped[datetime] = created_at_column()

    #: The only thing that takes an order off the time-derived track.
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )
    events: Mapped[list[OrderEvent]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def eta_minutes(self) -> int:
        """The ETA quoted to the user, which is just its two halves."""
        return self.prep_minutes + self.travel_minutes


class OrderEvent(Base):
    """One lifecycle transition, written when a read first observes it.

    Decision D10. There is no scheduler — `pg_cron` stops when Neon's compute
    suspends and Vercel Schedules fire at most every 15 minutes on Hobby — so
    nothing can advance an order in the background. Instead the status is a
    pure function of elapsed time, and `track_order` materialises whichever
    transitions should already have happened.

    `occurred_at` is the **derived** moment the transition happened, not the
    moment a read noticed it. A cron job could only ever record "I saw this at
    10:31"; this records "this happened at 10:27". `recorded_at` keeps the
    observation time too, so the gap between them is visible.

    The composite primary key makes the insert idempotent, so two concurrent
    `track_order` calls cannot write the same transition twice.
    """

    __tablename__ = "order_events"

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[OrderStatus] = mapped_column(String(20), primary_key=True)

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = created_at_column()

    order: Mapped[Order] = relationship(back_populates="events")


class OrderItem(Base):
    """A line on a placed order.

    Fully denormalised on purpose: name and price are copied, not joined. An
    order is a record of what was agreed, and it must still read correctly if
    the catalogue is reseeded or a dish is repriced afterwards.
    """

    __tablename__ = "order_items"

    id: Mapped[uuid.UUID] = uuid_pk()
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), nullable=False)

    dish_name: Mapped[str] = mapped_column(String(128), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Whole rupees, per unit.
    unit_price: Mapped[int] = mapped_column(Integer, nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")


class BudgetAcknowledgement(Base):
    """Proof that a high-value amount was actually shown to the user.

    The Rs 2000 re-ask was a two-call protocol — refuse once, succeed when the
    caller passes `acknowledge_budget=True`. But that flag is a tool argument
    the *model* controls, so an agent could set it on the very first call and
    skip the gate. An eval run did exactly that: it previewed a Rs 2,860 cart
    with `acknowledge_budget=True` and only then told the user the amount.

    So the acknowledgement is no longer a claim, it is a reference. The server
    records a row when it refuses, and only honours an acknowledgement that
    matches one — same user, same exact cart, still fresh. You cannot
    acknowledge a number you were never shown, because there is no row for it.

    Same shape as `order_confirmations`: state the server owns, not a boolean
    the caller asserts.
    """

    __tablename__ = "budget_acknowledgements"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    #: The exact cart the amount was quoted for. Change the cart and the
    #: acknowledgement no longer applies — the user agreed to Rs 2,860, not to
    #: "whatever this becomes".
    cart_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    subtotal: Mapped[int] = mapped_column(Integer, nullable=False)

    #: When the server refused and told the caller the amount.
    refused_at: Mapped[datetime] = created_at_column()
    #: When the caller came back having told the user. Null until then.
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
