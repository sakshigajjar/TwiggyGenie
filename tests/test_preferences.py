"""G2 — preference memory.

The interesting case is not "does it remember", it is "does remembering ever
let something unsafe through". It must not: a favourite is a suggestion, and
a suggestion still goes through the same guardrails as anything else.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Dish, Order, OrderConfirmation, OrderItem, Restaurant, User
from app.schemas.enums import Diet, VegType
from app.services.preferences import usual_orders, usuals_block


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        session.add(
            Restaurant(
                id="R001",
                name="Meghana's",
                city="Bengaluru",
                cuisine="Biryani",
                description="Biryani favourites in Bengaluru, cooked fresh.",
                lat=12.97,
                lng=77.59,
                rating=4.6,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            )
        )
        session.add_all(
            [
                Dish(
                    id="D0001",
                    restaurant_id="R001",
                    name="Paneer Biryani",
                    veg_type=VegType.VEG,
                    jain_friendly=False,
                    spice_level=3,
                    allergens=["dairy"],
                    price=320,
                    prep_minutes=20,
                    rating=4.5,
                ),
                Dish(
                    id="D0002",
                    restaurant_id="R001",
                    name="Jeera Rice",
                    veg_type=VegType.VEG,
                    jain_friendly=True,
                    spice_level=1,
                    allergens=[],
                    price=180,
                    prep_minutes=12,
                    rating=4.0,
                ),
            ]
        )
        await session.commit()
        yield session
    await engine.dispose()


async def _user(session, diet=Diet.VEG, allergens=None) -> User:
    user = User(
        diet=diet,
        allergens=allergens or [],
        city="Bengaluru",
        address="Bengaluru city centre",
        lat=12.96801,
        lng=77.58710,
    )
    session.add(user)
    await session.commit()
    return user


async def _past_order(session, user, dish_id, name, price, when_days_ago=1):
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_fingerprint="x" * 64,
        subtotal=price,
        expires_at=datetime.now(UTC),
    )
    session.add(confirmation)
    await session.commit()
    order = Order(
        user_id=user.id,
        restaurant_id="R001",
        confirmation_id=confirmation.id,
        subtotal=price,
        delivery_fee=0,
        delivery_address=user.address,
        delivery_lat=user.lat,
        delivery_lng=user.lng,
        prep_minutes=20,
        travel_minutes=20,
        placed_at=datetime.now(UTC) - timedelta(days=when_days_ago),
    )
    order.items.append(OrderItem(dish_id=dish_id, dish_name=name, quantity=1, unit_price=price))
    session.add(order)
    await session.commit()
    return order


async def test_a_new_user_has_no_usuals(db):
    """The common case for an eval token. The agent must cope with silence."""
    user = await _user(db)
    assert await usual_orders(db, user) == []
    assert usuals_block([]) is None


async def test_the_most_ordered_dish_comes_first(db):
    user = await _user(db)
    for _ in range(3):
        await _past_order(db, user, "D0001", "Paneer Biryani", 320)
    await _past_order(db, user, "D0002", "Jeera Rice", 180)

    usuals = await usual_orders(db, user)
    assert usuals[0].dish_name == "Paneer Biryani"
    assert usuals[0].times_ordered == 3
    assert usuals[0].restaurant_name == "Meghana's"


async def test_a_cancelled_order_is_not_a_preference(db):
    user = await _user(db)
    order = await _past_order(db, user, "D0001", "Paneer Biryani", 320)
    order.cancelled_at = datetime.now(UTC)
    await db.commit()

    assert await usual_orders(db, user) == []


async def test_a_favourite_that_is_no_longer_safe_is_flagged_not_hidden(db):
    """Someone develops a dairy allergy. The dish stays in the history — the
    agent needs to know *why* it cannot offer the usual, so it can say so."""
    user = await _user(db)
    await _past_order(db, user, "D0001", "Paneer Biryani", 320)

    user.allergens = ["dairy"]
    await db.commit()

    usuals = await usual_orders(db, user)
    assert len(usuals) == 1
    assert usuals[0].still_safe is False
    assert "dairy" in usuals[0].unsafe_reason

    block = usuals_block(usuals)
    assert "NOT SAFE NOW" in block
    assert "never offer one" in block.lower()


async def test_a_diet_change_also_invalidates_a_favourite(db):
    user = await _user(db, diet=Diet.VEG)
    await _past_order(db, user, "D0001", "Paneer Biryani", 320)

    user.diet = Diet.JAIN  # Paneer Biryani is veg but not jain_friendly
    await db.commit()

    usuals = await usual_orders(db, user)
    assert usuals[0].still_safe is False
    assert "jain" in usuals[0].unsafe_reason


async def test_one_users_history_never_leaks_into_anothers(db):
    alice = await _user(db)
    bob = await _user(db)
    await _past_order(db, alice, "D0001", "Paneer Biryani", 320)

    assert len(await usual_orders(db, alice)) == 1
    assert await usual_orders(db, bob) == []


async def test_the_block_tells_the_agent_not_to_skip_the_preview(db):
    """A usual is a suggestion, never a shortcut past the confirmation gate."""
    user = await _user(db)
    await _past_order(db, user, "D0002", "Jeera Rice", 180)
    block = usuals_block(await usual_orders(db, user))

    assert "Jeera Rice" in block
    assert "preview" in block.lower()


@pytest.mark.parametrize("count,expected", [(1, "once"), (2, "2 times")])
async def test_counts_read_naturally(db, count, expected):
    user = await _user(db)
    for _ in range(count):
        await _past_order(db, user, "D0002", "Jeera Rice", 180)
    assert expected in usuals_block(await usual_orders(db, user))
