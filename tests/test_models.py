"""Schema-level tests.

These assert the guarantees the *database* makes, not the ones application code
makes. Anything enforced only in Python can be bypassed by a second code path;
a constraint cannot. Each test below corresponds to a hole someone could
otherwise drive through.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ApiToken,
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
)
from app.schemas.enums import Diet, VegType


async def _seed_catalog(session: AsyncSession, restaurant_row: dict, dish_row: dict) -> None:
    session.add(Restaurant(**restaurant_row))
    session.add(Dish(**dish_row))
    await session.commit()


async def _make_user(session: AsyncSession) -> User:
    user = User(
        diet=Diet.VEG,
        allergens=["peanut"],
        default_budget=500,
        city="Bengaluru",
        address="Bengaluru city centre",
        lat=12.96801,
        lng=77.58710,
        is_eval_user=True,
    )
    session.add(user)
    await session.commit()
    return user


async def test_catalog_round_trips_dataset_values(session, restaurant_row, dish_row):
    """Dataset ids and values survive a write and read unchanged.

    The graders call get_menu on R001 and add_to_cart with D0001 literally, so
    a seed that renumbered or coerced anything would fail their tests, not ours.
    """
    await _seed_catalog(session, restaurant_row, dish_row)

    dish = await session.get(Dish, "D0001")
    assert dish is not None
    assert dish.restaurant_id == "R001"
    assert dish.price == 343
    assert dish.veg_type == VegType.VEG
    assert dish.allergens == []
    # spice_level 0 is legal even though the dataset README says 1-5.
    dish.spice_level = 0
    await session.commit()
    assert (await session.get(Dish, "D0001")).spice_level == 0


async def test_token_is_stored_only_as_a_hash(session):
    """D2: the raw bearer token must never reach the database."""
    user = await _make_user(session)
    raw = "tw_" + uuid.uuid4().hex
    session.add(ApiToken(user_id=user.id, token_hash=hashlib.sha256(raw.encode()).hexdigest()))
    await session.commit()

    stored = await session.scalar(select(ApiToken.token_hash))
    assert stored != raw
    assert len(stored) == 64
    assert stored == hashlib.sha256(raw.encode()).hexdigest()


async def test_user_can_hold_only_one_cart(session, restaurant_row, dish_row):
    """A second cart would silently split a user's items across two totals,
    which is how a budget check gets bypassed."""
    await _seed_catalog(session, restaurant_row, dish_row)
    user = await _make_user(session)
    user_id = user.id

    session.add(Cart(user_id=user_id, restaurant_id="R001"))
    await session.commit()

    session.add(Cart(user_id=user_id))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


async def test_same_dish_cannot_appear_twice_in_one_cart(session, restaurant_row, dish_row):
    """Two rows for one dish would give the cart two valid fingerprints (D3),
    so a stale confirmation could be made to match again."""
    await _seed_catalog(session, restaurant_row, dish_row)
    user = await _make_user(session)

    cart = Cart(user_id=user.id, restaurant_id="R001")
    cart.items.append(
        CartItem(dish_id="D0001", quantity=2, unit_price=343, dish_name="Mysore Masala Dosa")
    )
    session.add(cart)
    await session.commit()
    cart_id = cart.id

    session.add(
        CartItem(cart_id=cart_id, dish_id="D0001", quantity=1, unit_price=343, dish_name="x")
    )
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


async def test_cart_total_uses_snapshot_prices(session, restaurant_row, dish_row):
    """The cart totals from `unit_price`, not from a join to `dishes`, so a
    preview and the order it becomes agree even if the catalogue changes."""
    await _seed_catalog(session, restaurant_row, dish_row)
    user = await _make_user(session)

    cart = Cart(user_id=user.id, restaurant_id="R001")
    cart.items.append(
        CartItem(dish_id="D0001", quantity=2, unit_price=343, dish_name="Mysore Masala Dosa")
    )
    session.add(cart)
    await session.commit()

    dish = await session.get(Dish, "D0001")
    dish.price = 999
    await session.commit()

    assert sum(i.unit_price * i.quantity for i in cart.items) == 686


async def test_one_confirmation_cannot_back_two_orders(session, restaurant_row, dish_row):
    """D3 / guardrail G9. The atomic consume is the primary defence; this
    unique constraint is the backstop if that statement is ever rewritten."""
    await _seed_catalog(session, restaurant_row, dish_row)
    user = await _make_user(session)
    user_id, address, lat, lng = user.id, user.address, user.lat, user.lng

    confirmation = OrderConfirmation(
        user_id=user_id,
        cart_fingerprint="a" * 64,
        subtotal=686,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(confirmation)
    await session.commit()
    confirmation_id = confirmation.id

    def build_order() -> Order:
        order = Order(
            user_id=user_id,
            restaurant_id="R001",
            confirmation_id=confirmation_id,
            subtotal=686,
            delivery_address=address,
            delivery_lat=lat,
            delivery_lng=lng,
            prep_minutes=15,
            travel_minutes=16,
        )
        order.items.append(
            OrderItem(dish_id="D0001", dish_name="Mysore Masala Dosa", quantity=2, unit_price=343)
        )
        return order

    session.add(build_order())
    await session.commit()

    session.add(build_order())
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


async def test_orders_have_no_status_column(session):
    """The lifecycle is derived from `placed_at`, not stored.

    A status column would need a worker to advance it, and there is no worker
    on serverless. If someone adds one later, this test should make them
    explain why.
    """
    assert "status" not in Order.__table__.columns
    assert "placed_at" in Order.__table__.columns
    assert "cancelled_at" in Order.__table__.columns


async def test_confirmation_defaults_are_safe(session):
    """A confirmation is unconsumed and not high-value until something says so."""
    user = await _make_user(session)
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_fingerprint="b" * 64,
        subtotal=100,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(confirmation)
    await session.commit()

    assert confirmation.consumed_at is None
    assert confirmation.requires_high_value_confirm is False
