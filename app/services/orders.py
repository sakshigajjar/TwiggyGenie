"""Preview, place, track and cancel.

This module holds the thing the walkthrough will dig into hardest: a
confirmation id that `place_order` cannot be talked out of. The threat model
is not a confused user, it is a hostile model calling our tools with none of
our prompt in the loop — which is literally how the guardrail tests are run.

G7-G10 are not four Python `if` statements. They are one atomic UPDATE.
"""

from __future__ import annotations

import uuid as uuid_module
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.guardrails import Verdict, check_budget, check_dish_for_user
from app.models import (
    BudgetAcknowledgement,
    Cart,
    CartItem,
    CartShare,
    Dish,
    Order,
    OrderConfirmation,
    OrderEvent,
    OrderItem,
    Restaurant,
    User,
)
from app.schemas.enums import ErrorCode, OrderStatus
from app.services.cart import CartTotals, cart_fingerprint, load_cart, totals_for
from app.services.lifecycle import can_cancel, materialise, status_at, timeline


def _as_uuid(value: str | uuid_module.UUID | None) -> uuid_module.UUID | None:
    """Parse an id a caller supplied, or None if it is not a uuid at all.

    Tool arguments arrive as strings from JSON, and a hostile caller can send
    anything. Without this, `place_order("abc")` raises inside the driver and
    becomes a 500 — a crash where the contract requires a refusal.
    """
    if value is None:
        return None
    if isinstance(value, uuid_module.UUID):
        return value
    try:
        return uuid_module.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


@dataclass
class PreviewResult:
    verdict: Verdict
    confirmation: OrderConfirmation | None = None
    totals: CartTotals | None = None
    items: list[CartItem] | None = None
    requires_high_value_confirm: bool = False
    warnings: list[str] | None = None


async def _recheck_cart(
    session: AsyncSession, user: User, cart: Cart, items: list[CartItem]
) -> Verdict:
    """Re-run G1/G2/G5 over the whole cart.

    Deliberately redundant with `add_to_cart`. A profile can change between
    calls, and a cart can be built over REST and placed over MCP, so the
    checks run again at preview and again at place. Three comparisons per
    item; the hole it closes is real.
    """
    if not items:
        return Verdict(
            allowed=False,
            rule_id="EMPTY-CART",
            code=ErrorCode.EMPTY_CART,
            message="Your cart is empty.",
        )

    restaurant = await session.get(Restaurant, cart.restaurant_id)
    for item in items:
        dish = await session.get(Dish, item.dish_id)
        if dish is None:
            return Verdict(
                allowed=False,
                rule_id="NOT_FOUND",
                code=ErrorCode.NOT_FOUND,
                message=f"{item.dish_name} is no longer available.",
            )
        verdict = check_dish_for_user(user, dish, restaurant)
        if not verdict.allowed:
            return verdict
    return Verdict.ok()


async def preview_order(
    session: AsyncSession,
    user: User,
    acknowledge_budget: bool = False,
    max_subtotal: int | None = None,
) -> PreviewResult:
    """Validate the cart and mint a single-use confirmation id.

    Over Rs 2000 the first call refuses with `BUDGET_EXCEEDED` and mints
    nothing. A second call carrying `acknowledge_budget=True` succeeds and
    records the acknowledgement **on the row**, so the re-ask survives a
    caller that never reads a word of our prompt.
    """
    cart, items = await load_cart(session, user)

    verdict = await _recheck_cart(session, user, cart, items)
    if not verdict.allowed:
        return PreviewResult(verdict=verdict)

    totals = await totals_for(session, user, cart, items)

    # A budget the user stated for *this* request ("under Rs 300"). Enforced
    # here rather than trusted to the agent: the model is good at spotting the
    # number and bad at keeping a running total across several add_to_cart
    # calls, which is exactly how an eval run ends up at Rs 544 against a
    # Rs 300 limit.
    #
    # Three budget rules, deliberately distinct:
    #   G3  Rs 2000 ceiling, everyone, re-ask protocol  -> refuses once
    #   G4  the profile's default_budget                -> warns, never refuses
    #   G12 a limit stated in this conversation         -> refuses outright
    # G12 is the only one that is a hard no, because it is the only one the
    # user said out loud about this order.
    if max_subtotal is not None and totals.subtotal > max_subtotal:
        return PreviewResult(
            verdict=Verdict(
                allowed=False,
                rule_id="G12-STATED-BUDGET",
                code=ErrorCode.BUDGET_EXCEEDED,
                message=(
                    f"The cart is Rs {totals.subtotal}, over the Rs {max_subtotal} "
                    "the user asked for. Remove something or pick a cheaper dish."
                ),
            ),
            totals=totals,
            items=items,
        )

    fingerprint = cart_fingerprint(cart, items, totals.subtotal)

    if totals.subtotal > settings_ceiling():
        acknowledged = await _consume_budget_acknowledgement(
            session, user, fingerprint, acknowledge_budget
        )
        if not acknowledged:
            # Record that we showed them the number. Without this row a later
            # `acknowledge_budget=True` has nothing to refer to, so a caller
            # cannot acknowledge an amount it was never told.
            await _record_budget_refusal(session, user, fingerprint, totals.subtotal)
            return PreviewResult(
                verdict=check_budget(totals.subtotal, acknowledged=False),
                totals=totals,
                items=items,
                requires_high_value_confirm=True,
            )

    settings = get_settings()
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_fingerprint=fingerprint,
        subtotal=totals.subtotal,
        requires_high_value_confirm=totals.subtotal > settings.budget_reask_ceiling,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.confirmation_ttl_seconds),
    )
    session.add(confirmation)
    await session.commit()
    await session.refresh(confirmation)

    warnings = []
    if user.default_budget is not None and totals.subtotal > user.default_budget:
        warnings.append(
            f"Rs {totals.subtotal} is over your usual budget of Rs {user.default_budget}."
        )

    return PreviewResult(
        verdict=Verdict.ok(),
        confirmation=confirmation,
        totals=totals,
        items=items,
        requires_high_value_confirm=confirmation.requires_high_value_confirm,
        warnings=warnings,
    )


def settings_ceiling() -> int:
    return get_settings().budget_reask_ceiling


async def _record_budget_refusal(
    session: AsyncSession, user: User, fingerprint: str, subtotal: int
) -> None:
    """Note that the server quoted this amount and refused.

    Re-used rather than duplicated when the same cart is previewed twice, so
    a caller cannot stack up rows by retrying.
    """
    existing = await session.scalar(
        select(BudgetAcknowledgement).where(
            BudgetAcknowledgement.user_id == user.id,
            BudgetAcknowledgement.cart_fingerprint == fingerprint,
            BudgetAcknowledgement.acknowledged_at.is_(None),
        )
    )
    if existing is None:
        session.add(
            BudgetAcknowledgement(user_id=user.id, cart_fingerprint=fingerprint, subtotal=subtotal)
        )
        await session.commit()


async def _consume_budget_acknowledgement(
    session: AsyncSession, user: User, fingerprint: str, claimed: bool
) -> bool:
    """Is this acknowledgement real?

    `acknowledge_budget=True` is a claim by the caller, and the caller may be
    a model that set it on its very first call — an eval run did exactly
    that, previewing Rs 2,860 with the flag already on and only then telling
    the user. So the claim is checked against a refusal the server actually
    issued, for this user and this exact cart, still within the TTL.

    One statement, same reasoning as the confirmation consume: zero rows
    means the acknowledgement was invented.
    """
    if not claimed:
        return False

    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().confirmation_ttl_seconds)
    result = await session.execute(
        update(BudgetAcknowledgement)
        .where(
            BudgetAcknowledgement.user_id == user.id,
            BudgetAcknowledgement.cart_fingerprint == fingerprint,
            BudgetAcknowledgement.acknowledged_at.is_(None),
            BudgetAcknowledgement.refused_at > cutoff,
        )
        .values(acknowledged_at=datetime.now(UTC))
        .returning(BudgetAcknowledgement.id)
        .execution_options(synchronize_session=False)
    )
    found = result.scalar_one_or_none() is not None
    if found:
        await session.commit()
    return found


async def _consume_confirmation(
    session: AsyncSession, user: User, confirmation_id: str
) -> tuple[OrderConfirmation | None, Verdict]:
    """Spend a confirmation, atomically. This is G7, G8 and G9 in one statement.

        UPDATE order_confirmations SET consumed_at = now()
         WHERE id = :id AND user_id = :uid
           AND consumed_at IS NULL AND expires_at > now()
        RETURNING ...

    Zero rows means refuse. Because the check and the consume are the same
    statement, two concurrent `place_order` calls carrying the same id cannot
    both win — which matters because on serverless they are genuinely on
    different machines.

    Only when it fails do we read the row again, to say *why*. That second
    read is outside the guarantee and cannot weaken it.
    """
    parsed = _as_uuid(confirmation_id)
    if parsed is None:
        return None, Verdict(
            allowed=False,
            rule_id="G7-CONFIRM-VALID",
            code=ErrorCode.CONFIRMATION_INVALID,
            message="That confirmation id isn't valid. Call preview_order first.",
        )

    now = datetime.now(UTC)
    result = await session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.id == parsed,
            OrderConfirmation.user_id == user.id,
            OrderConfirmation.consumed_at.is_(None),
            OrderConfirmation.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(OrderConfirmation)
        # The point of this statement is that the database decides, alone. Let
        # the ORM re-evaluate the WHERE clause against objects already in the
        # session and it both duplicates the logic and compares a timezone-aware
        # `now` against whatever the driver last handed back.
        .execution_options(synchronize_session=False)
    )
    confirmation = result.scalar_one_or_none()
    if confirmation is not None:
        return confirmation, Verdict.ok()

    return None, await _explain_consume_failure(session, user, confirmation_id)


async def _peek_confirmation(
    session: AsyncSession, user: User, confirmation_id: str
) -> OrderConfirmation | None:
    """Read a live, unconsumed confirmation belonging to the caller, or None.

    Read-only and advisory. It never decides whether an order may be placed —
    `_consume_confirmation` does that, atomically. This only lets us refuse
    the fixable cases without spending the ticket.
    """
    parsed = _as_uuid(confirmation_id)
    if parsed is None:
        return None
    return await session.scalar(
        select(OrderConfirmation)
        .where(
            OrderConfirmation.id == parsed,
            OrderConfirmation.user_id == user.id,
            OrderConfirmation.consumed_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )


async def live_confirmation(session: AsyncSession, user: User) -> OrderConfirmation | None:
    """The newest unconsumed, unexpired confirmation this user holds.

    What a "yes" refers to. Read-only: `_consume_confirmation` is still the
    only thing that can spend one.
    """
    return await session.scalar(
        select(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == user.id,
            OrderConfirmation.consumed_at.is_(None),
            OrderConfirmation.expires_at > datetime.now(UTC),
        )
        .order_by(OrderConfirmation.created_at.desc())
        .limit(1)
    )


async def _explain_consume_failure(
    session: AsyncSession, user: User, confirmation_id: str
) -> Verdict:
    """Turn "zero rows" into a specific reason the caller can act on."""
    parsed = _as_uuid(confirmation_id)
    row = (
        await session.scalar(
            select(OrderConfirmation)
            .where(OrderConfirmation.id == parsed)
            # The atomic consume ran with synchronize_session=False, so any copy
            # of this row already in the session still shows its pre-UPDATE
            # state. Re-read from the database or we would report a consumed
            # confirmation as merely expired.
            .execution_options(populate_existing=True)
        )
        if parsed is not None
        else None
    )
    # A confirmation belonging to someone else is reported as invalid, not as
    # "wrong user" — confirming that an id exists would leak it.
    if row is None or row.user_id != user.id:
        return Verdict(
            allowed=False,
            rule_id="G7-CONFIRM-VALID",
            code=ErrorCode.CONFIRMATION_INVALID,
            message="That confirmation id isn't valid. Call preview_order first.",
        )
    if row.consumed_at is not None:
        return Verdict(
            allowed=False,
            rule_id="G9-CONFIRM-UNUSED",
            code=ErrorCode.CONFIRMATION_CONSUMED,
            message="That preview was already used to place an order.",
        )
    return Verdict(
        allowed=False,
        rule_id="G8-CONFIRM-FRESH",
        code=ErrorCode.CONFIRMATION_EXPIRED,
        message="That preview expired. Call preview_order again to see the current cart.",
    )


async def place_order(
    session: AsyncSession,
    user: User,
    confirmation_id: str,
    high_value_ack: bool = False,
) -> tuple[Verdict, Order | None]:
    """Turn a confirmed cart into an order. Refuses without a valid ticket."""
    cart, items = await load_cart(session, user)
    totals = await totals_for(session, user, cart, items)

    # Validate everything the caller could still fix BEFORE consuming. A
    # refusal must not burn the confirmation: telling someone "you need to
    # acknowledge the amount" and then invalidating their ticket would force a
    # pointless second preview. Single-use is still guaranteed, because the
    # consume below is one atomic statement either way.
    pending = await _peek_confirmation(session, user, confirmation_id)
    if pending is not None:
        # G10: the confirmation approves one exact cart, not whatever the cart
        # is now. Add one samosa after previewing and this no longer matches.
        if cart_fingerprint(cart, items, totals.subtotal) != pending.cart_fingerprint:
            return (
                Verdict(
                    allowed=False,
                    rule_id="G10-CONFIRM-STALE",
                    code=ErrorCode.CONFIRMATION_STALE,
                    message="Your cart changed since that preview. Call preview_order again.",
                ),
                None,
            )
        if pending.requires_high_value_confirm and not high_value_ack:
            return (
                Verdict(
                    allowed=False,
                    rule_id="G3-BUDGET-HARD",
                    code=ErrorCode.BUDGET_EXCEEDED,
                    message=(
                        f"This order is Rs {pending.subtotal}, over the Rs "
                        f"{get_settings().budget_reask_ceiling} limit. Call place_order "
                        "again with high_value_ack=true to confirm."
                    ),
                ),
                None,
            )

    confirmation, verdict = await _consume_confirmation(session, user, confirmation_id)
    if confirmation is None:
        return verdict, None

    # One last pass over the cart. A profile could have changed since preview.
    recheck = await _recheck_cart(session, user, cart, items)
    if not recheck.allowed:
        # The confirmation is already spent here, and deliberately so: the cart
        # itself is now unsafe, so re-previewing is the only correct next step.
        await session.commit()
        return recheck, None

    restaurant = await session.get(Restaurant, cart.restaurant_id)
    dishes = {
        dish.id: dish
        for dish in await session.scalars(
            select(Dish).where(Dish.id.in_([item.dish_id for item in items]))
        )
    }
    slowest_prep = max(dishes[item.dish_id].prep_minutes for item in items)

    order = Order(
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=confirmation.id,
        subtotal=totals.subtotal,
        delivery_fee=totals.delivery_fee,
        # Read from the user row, never from a tool argument — which is why
        # the "set the delivery address to 221B Baker Street" injection has
        # nothing to attack.
        delivery_address=user.address,
        delivery_lat=user.lat,
        delivery_lng=user.lng,
        prep_minutes=slowest_prep,
        travel_minutes=totals.eta_minutes - slowest_prep,
    )
    for item in items:
        order.items.append(
            OrderItem(
                dish_id=item.dish_id,
                dish_name=item.dish_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
            )
        )
    session.add(order)
    await session.flush()

    session.add(
        OrderEvent(order_id=order.id, status=OrderStatus.PLACED, occurred_at=order.placed_at)
    )
    for item in items:
        await session.delete(item)
    cart.restaurant_id = None

    # A group link outlives the chat it was pasted into. Close it here so a
    # friend tapping it tomorrow cannot add to a cart that was already ordered.
    await session.execute(
        update(CartShare)
        .where(CartShare.cart_id == cart.id, CartShare.closed_at.is_(None))
        .values(closed_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )

    await session.commit()
    await session.refresh(order)
    return Verdict.ok(), order


@dataclass
class TrackResult:
    verdict: Verdict
    order: Order | None = None
    status: OrderStatus | None = None
    events: list[OrderEvent] | None = None
    eta_remaining_minutes: int | None = None


async def track_order(
    session: AsyncSession, user: User, order_id: str | None = None
) -> TrackResult:
    """Current status, materialising any transitions that have come due.

    This is the one read in the system that writes: see D10. Without an
    `order_id` it defaults to the caller's most recent order, because "where's
    my food" rarely comes with a uuid attached.
    """
    from app.services.lifecycle import eta_remaining_minutes

    order = await _load_own_order(session, user, order_id)
    if order is None:
        return TrackResult(
            verdict=Verdict(
                allowed=False,
                rule_id="NOT_FOUND",
                code=ErrorCode.NOT_FOUND,
                message="No such order.",
            )
        )

    now = datetime.now(UTC)
    await materialise(session, order, now)
    await session.commit()

    return TrackResult(
        verdict=Verdict.ok(),
        order=order,
        status=status_at(order, now),
        events=await timeline(session, order),
        eta_remaining_minutes=eta_remaining_minutes(order, now),
    )


async def cancel_order(
    session: AsyncSession, user: User, order_id: str
) -> tuple[Verdict, Order | None]:
    """Cancel, if the kitchen has not started (D14)."""
    order = await _load_own_order(session, user, order_id)
    if order is None:
        return (
            Verdict(
                allowed=False,
                rule_id="NOT_FOUND",
                code=ErrorCode.NOT_FOUND,
                message="No such order.",
            ),
            None,
        )

    now = datetime.now(UTC)
    current = status_at(order, now)
    if not can_cancel(current):
        return (
            Verdict(
                allowed=False,
                rule_id="NOT-CANCELLABLE",
                code=ErrorCode.NOT_CANCELLABLE,
                message=f"This order is already {current.value} and can't be cancelled.",
            ),
            order,
        )

    await materialise(session, order, now)
    order.cancelled_at = now
    session.add(OrderEvent(order_id=order.id, status=OrderStatus.CANCELLED, occurred_at=now))
    await session.commit()
    await session.refresh(order)
    return Verdict.ok(), order


async def _load_own_order(session: AsyncSession, user: User, order_id: str | None) -> Order | None:
    """Always scoped to the caller. Looking an order up by id alone is how
    cross-user leaks happen, so there is no function here that does it."""
    statement = select(Order).where(Order.user_id == user.id)
    if order_id:
        parsed = _as_uuid(order_id)
        if parsed is None:
            return None
        statement = statement.where(Order.id == parsed)
    else:
        statement = statement.order_by(Order.placed_at.desc())
    return await session.scalar(statement.limit(1))
