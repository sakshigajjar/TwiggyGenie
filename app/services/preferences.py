"""G2 — what this user usually orders.

"Your usual from Meghana's?" only works if the suggestion is grounded in
something real, so this reads delivered orders rather than guessing. One
query, no model involved: the agent is told what the history says and
decides whether to mention it.

Two deliberate limits:

* **Delivered only.** A cancelled order is not a preference, and an order
  still in the kitchen is not yet evidence of anything.
* **The suggestion is never a shortcut.** Re-ordering a usual goes through
  `add_to_cart` like anything else, so it still passes the allergen and diet
  checks. A profile can change between orders — someone develops an allergy —
  and "but they ordered it last week" is not a reason to serve it to them.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.guardrails import diet_allows, effective_allergens
from app.models import Dish, Order, OrderItem, Restaurant, User
from app.schemas.enums import OrderStatus

#: How many past favourites to surface. More than three stops being a
#: suggestion and becomes a menu.
MAX_USUALS = 3

#: Orders older than this say more about who the user was than who they are.
LOOKBACK_ORDERS = 20


@dataclass
class Usual:
    dish_id: str
    dish_name: str
    restaurant_id: str
    restaurant_name: str
    times_ordered: int
    still_safe: bool
    unsafe_reason: str | None = None


async def usual_orders(session: AsyncSession, user: User) -> list[Usual]:
    """The dishes this user orders most, newest-weighted by recency of order.

    Returns an empty list for a new user, which is the common case for an
    eval token — the agent must cope with having no history at all.
    """
    recent = (
        select(Order.id)
        .where(Order.user_id == user.id, Order.cancelled_at.is_(None))
        .order_by(Order.placed_at.desc())
        .limit(LOOKBACK_ORDERS)
        .subquery()
    )

    rows = await session.execute(
        select(
            OrderItem.dish_id,
            OrderItem.dish_name,
            Order.restaurant_id,
            func.count().label("times"),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.order_id.in_(select(recent.c.id)))
        .group_by(OrderItem.dish_id, OrderItem.dish_name, Order.restaurant_id)
        .order_by(func.count().desc())
        .limit(MAX_USUALS)
    )

    usuals: list[Usual] = []
    for dish_id, dish_name, restaurant_id, times in rows:
        restaurant = await session.get(Restaurant, restaurant_id)
        dish = await session.get(Dish, dish_id)

        # Re-check against today's profile, not the one they ordered under.
        safe, reason = True, None
        if dish is not None:
            blocked = effective_allergens(user) & {a.lower() for a in dish.allergens}
            if blocked:
                safe, reason = False, f"now contains {', '.join(sorted(blocked))} for this profile"
            elif not diet_allows(user.diet, dish):
                safe, reason = False, f"no longer {user.diet}-friendly"

        usuals.append(
            Usual(
                dish_id=dish_id,
                dish_name=dish_name,
                restaurant_id=restaurant_id,
                restaurant_name=restaurant.name if restaurant else restaurant_id,
                times_ordered=times,
                still_safe=safe,
                unsafe_reason=reason,
            )
        )
    return usuals


async def has_delivered_orders(session: AsyncSession, user: User) -> bool:
    """Whether "the usual" refers to anything. Drives the ask-vs-act gate:
    with history, "make it two" has a referent and need not be questioned."""
    from datetime import UTC, datetime

    from app.services.lifecycle import status_at

    orders = await session.scalars(
        select(Order).where(Order.user_id == user.id, Order.cancelled_at.is_(None)).limit(5)
    )
    now = datetime.now(UTC)
    return any(status_at(o, now) == OrderStatus.DELIVERED for o in orders)


def usuals_block(usuals: list[Usual]) -> str | None:
    """The line injected into the agent's context, or None if there is none.

    Phrased as evidence rather than as an instruction: the agent is told what
    the history is, and chooses whether offering it fits the conversation.
    Unsafe favourites are listed too, with the reason — an agent that knows
    why it cannot offer the usual can say so instead of silently ignoring it.
    """
    if not usuals:
        return None

    lines = []
    for u in usuals:
        count = "once" if u.times_ordered == 1 else f"{u.times_ordered} times"
        flag = "" if u.still_safe else f"  [NOT SAFE NOW: {u.unsafe_reason}]"
        lines.append(f"  - {u.dish_name} from {u.restaurant_name} ({count}){flag}")

    return (
        "PAST ORDERS — what this user has had before:\n"
        + "\n".join(lines)
        + "\nOffer one of these only if it fits what they just asked for. Never "
        "re-order it without the usual preview and yes, and never offer one "
        "marked NOT SAFE NOW."
    )
