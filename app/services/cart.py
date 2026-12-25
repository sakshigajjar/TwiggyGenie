"""Carts.

Every mutation goes through the guardrail engine before it touches a row.
This is the layer the brief means by "guardrails in code, not just the
prompt": the MCP tool and the REST route both call these functions, so there
is no path into the cart that skips a check.

Prices and names are snapshotted onto `cart_items` rather than joined from
`dishes`, so a preview and the order it becomes agree even if the catalogue
is reseeded in between.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.guardrails import Verdict, budget_warning, check_add_to_cart
from app.models import Cart, CartItem, Dish, Restaurant, User
from app.services.eta import delivery_fee, eta_minutes, haversine_km


@dataclass
class CartTotals:
    subtotal: int
    delivery_fee: int
    total: int
    eta_minutes: int
    distance_km: float


async def get_or_create_cart(session: AsyncSession, user: User) -> Cart:
    """One cart per user, guaranteed by a unique constraint rather than by luck.

    The insert is **committed**, not just flushed. A flush holds a lock on the
    new row under `UNIQUE(user_id)` until its transaction ends, so any second
    session asking for the same user's cart blocks until it times out — which
    is exactly what happens when the agent's tools each open their own session
    while an outer one is still open. Observed as a five-minute stall on
    `add_to_cart` before this was committed here.

    Creating an empty cart is also not something anyone would want to roll
    back, so there is nothing to lose by committing it immediately.
    """
    cart = await session.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is not None:
        return cart

    cart = Cart(user_id=user.id)
    session.add(cart)
    try:
        await session.commit()
    except IntegrityError:
        # Another session created it between the SELECT and the INSERT. The
        # constraint did its job; take theirs.
        await session.rollback()
        return await session.scalar(select(Cart).where(Cart.user_id == user.id))
    await session.refresh(cart)
    return cart


async def add_to_cart(
    session: AsyncSession,
    user: User,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    requested_allergens: list[str] | None = None,
) -> tuple[Verdict, Cart | None]:
    """Add or set the quantity of a dish.

    `mode="set"` exists because "make it two" means *two*, not two more. It is
    the single most repeated multi-turn phrase in the sample intents, and
    without it the agent has to guess.
    """
    dish = await session.get(Dish, dish_id)
    if dish is None:
        return Verdict(allowed=False, rule_id="NOT_FOUND", message=f"No dish {dish_id}."), None

    restaurant = await session.get(Restaurant, dish.restaurant_id)
    cart = await get_or_create_cart(session, user)

    verdict = check_add_to_cart(user, dish, restaurant, cart.restaurant_id, requested_allergens)
    if not verdict.allowed:
        return verdict, cart

    existing = await session.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    if existing is None:
        session.add(
            CartItem(
                cart_id=cart.id,
                dish_id=dish.id,
                quantity=quantity,
                unit_price=dish.price,
                dish_name=dish.name,
            )
        )
    elif mode == "set":
        existing.quantity = quantity
    else:
        existing.quantity += quantity

    cart.restaurant_id = dish.restaurant_id
    await session.commit()
    await session.refresh(cart)
    return Verdict.ok(), cart


async def remove_from_cart(session: AsyncSession, user: User, dish_id: str) -> tuple[Verdict, Cart]:
    """Drop one dish. Needed for "swap the paneer for something less spicy"."""
    cart = await get_or_create_cart(session, user)
    await session.execute(
        delete(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    await session.flush()
    await _clear_restaurant_if_empty(session, cart)
    await session.commit()
    await session.refresh(cart)
    return Verdict.ok(), cart


async def clear_cart(session: AsyncSession, user: User) -> Cart:
    cart = await get_or_create_cart(session, user)
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    await session.commit()
    await session.refresh(cart)
    return cart


async def _clear_restaurant_if_empty(session: AsyncSession, cart: Cart) -> None:
    """An empty cart belongs to no restaurant, so the next add can go anywhere."""
    remaining = await session.scalar(select(CartItem).where(CartItem.cart_id == cart.id).limit(1))
    if remaining is None:
        cart.restaurant_id = None


async def load_cart(session: AsyncSession, user: User) -> tuple[Cart, list[CartItem]]:
    cart = await get_or_create_cart(session, user)
    items = list(
        await session.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_name)
        )
    )
    return cart, items


async def totals_for(
    session: AsyncSession, user: User, cart: Cart, items: list[CartItem]
) -> CartTotals:
    """Subtotal, fee, total and ETA — all computed here, never sent by a client.

    Cart ETA uses the **maximum** prep time across items, not the sum: a
    kitchen cooks in parallel.
    """
    subtotal = sum(item.unit_price * item.quantity for item in items)
    if not items or cart.restaurant_id is None:
        return CartTotals(0, 0, 0, 0, 0.0)

    restaurant = await session.get(Restaurant, cart.restaurant_id)
    distance = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)

    dishes = await session.scalars(
        select(Dish).where(Dish.id.in_([item.dish_id for item in items]))
    )
    slowest_prep = max((dish.prep_minutes for dish in dishes), default=0)

    fee = delivery_fee(subtotal, distance)
    return CartTotals(
        subtotal=subtotal,
        delivery_fee=fee,
        total=subtotal + fee,
        eta_minutes=eta_minutes(slowest_prep, distance),
        distance_km=round(distance, 2),
    )


def cart_fingerprint(cart: Cart, items: list[CartItem], subtotal: int) -> str:
    """SHA-256 over the exact cart a confirmation approves (D3).

    Sorted by dish id so the same cart always hashes the same way regardless
    of insertion order. Quantity and price are both in the hash: a reprice
    between preview and place should invalidate the confirmation just as a
    changed quantity does.
    """
    parts = [str(cart.restaurant_id)]
    for item in sorted(items, key=lambda i: i.dish_id):
        parts.append(f"{item.dish_id}:{item.quantity}:{item.unit_price}")
    parts.append(str(subtotal))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


async def budget_note(user: User, totals: CartTotals) -> str | None:
    """G4, the soft warning. Never blocks."""
    return budget_warning(user, totals.subtotal)
