"""The derived order lifecycle (D10).

Every test drives a fake clock rather than sleeping, which is the whole point
of deriving status from `placed_at` instead of storing it.

Everything below is expressed in **simulated minutes**, which is the unit the
schedule is written in. `at()` converts to wall-clock using SIM_SPEED, so the
tests stay correct if the default changes.

For an order with prep=15 and travel=25 the boundaries are:
    PLACED            0.00
    ACCEPTED          0.50
    PREPARING         1.25
    OUT_FOR_DELIVERY 16.25   (+ prep)
    DELIVERED        41.25   (+ travel)
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.models import Order, OrderConfirmation, OrderEvent, User
from app.schemas.enums import Diet, OrderStatus
from app.services.lifecycle import (
    can_cancel,
    eta_remaining_minutes,
    materialise,
    schedule_for,
    status_at,
    timeline,
)

PLACED_AT = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)


def make_order(prep_minutes: int = 15, travel_minutes: int = 25) -> Order:
    """An unsaved Order — enough for the pure functions, no database needed."""
    return Order(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        restaurant_id="R001",
        confirmation_id=uuid.uuid4(),
        subtotal=686,
        delivery_fee=71,
        delivery_address="Bengaluru city centre",
        delivery_lat=12.96801,
        delivery_lng=77.58710,
        prep_minutes=prep_minutes,
        travel_minutes=travel_minutes,
        placed_at=PLACED_AT,
    )


def at(sim_minutes: float) -> datetime:
    """Wall-clock time at which `sim_minutes` of simulated time have passed."""
    real_minutes = sim_minutes / get_settings().sim_speed
    return PLACED_AT + timedelta(minutes=real_minutes)


def test_schedule_is_cumulative_and_ordered():
    schedule = schedule_for(prep_minutes=15, travel_minutes=25)
    assert [s for s, _ in schedule] == [
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
        OrderStatus.PREPARING,
        OrderStatus.OUT_FOR_DELIVERY,
        OrderStatus.DELIVERED,
    ]
    offsets = [o for _, o in schedule]
    assert offsets == [0.0, 0.5, 1.25, 16.25, 41.25]
    assert offsets == sorted(offsets), "the lifecycle is forward-only"


def test_a_slow_kitchen_sits_in_preparing_for_longer():
    quick = schedule_for(prep_minutes=10, travel_minutes=20)
    slow = schedule_for(prep_minutes=30, travel_minutes=20)
    assert slow[3][1] - slow[2][1] == 30
    assert quick[3][1] - quick[2][1] == 10


@pytest.mark.parametrize(
    ("sim_minutes", "expected"),
    [
        (0.0, OrderStatus.PLACED),
        (0.49, OrderStatus.PLACED),
        (0.50, OrderStatus.ACCEPTED),  # exactly on the boundary counts
        (1.24, OrderStatus.ACCEPTED),
        (1.25, OrderStatus.PREPARING),
        (16.24, OrderStatus.PREPARING),
        (16.25, OrderStatus.OUT_FOR_DELIVERY),  # 1.25 + 15 min of cooking
        (41.24, OrderStatus.OUT_FOR_DELIVERY),
        (41.25, OrderStatus.DELIVERED),  # + 25 min of riding
        (9999.0, OrderStatus.DELIVERED),  # terminal, never rolls past
    ],
)
def test_status_at_each_boundary(sim_minutes, expected):
    assert status_at(make_order(), at(sim_minutes)) == expected


def test_cancellation_overrides_the_derived_status():
    order = make_order()
    order.cancelled_at = at(5)
    assert status_at(order, at(9999)) == OrderStatus.CANCELLED


def test_status_is_identical_on_two_instances():
    """Two serverless instances asking at the same moment must agree.

    They share no memory, so the only way this holds is if the answer is a
    function of stored data plus the clock — which is the design.
    """
    order = make_order()
    moment = at(20)
    assert status_at(order, moment) == status_at(make_order(), moment)


def test_eta_remaining_counts_down_and_floors_at_zero():
    order = make_order()
    assert eta_remaining_minutes(order, at(0)) == 41
    assert eta_remaining_minutes(order, at(20)) == 21
    assert eta_remaining_minutes(order, at(41.25)) == 0
    assert eta_remaining_minutes(order, at(9999)) == 0


def test_cancel_window_closes_once_cooking_starts():
    assert can_cancel(OrderStatus.PLACED)
    assert can_cancel(OrderStatus.ACCEPTED)
    assert can_cancel(OrderStatus.PREPARING)
    assert not can_cancel(OrderStatus.OUT_FOR_DELIVERY)
    assert not can_cancel(OrderStatus.DELIVERED)
    assert not can_cancel(OrderStatus.CANCELLED)


# --- materialisation, against a real session --------------------------------


async def _persist(session, prep=15, travel=25) -> Order:
    user = User(
        diet=Diet.NONVEG,
        allergens=[],
        city="Bengaluru",
        address="Bengaluru city centre",
        lat=12.96801,
        lng=77.58710,
    )
    session.add(user)
    await session.commit()

    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_fingerprint="a" * 64,
        subtotal=686,
        expires_at=PLACED_AT,
    )
    session.add(confirmation)
    await session.commit()

    order = make_order(prep, travel)
    order.user_id = user.id
    order.confirmation_id = confirmation.id
    session.add(order)
    await session.commit()
    return order


async def test_materialise_writes_only_what_has_happened(session):
    order = await _persist(session)
    await materialise(session, order, at(2))  # PLACED, ACCEPTED, PREPARING
    await session.commit()

    assert [e.status for e in await timeline(session, order)] == [
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
        OrderStatus.PREPARING,
    ]


async def test_occurred_at_is_derived_not_observed(session):
    """The point of D10: we record when it happened, not when we looked."""
    order = await _persist(session)
    observed_at = at(100)  # long after DELIVERED
    await materialise(session, order, observed_at)
    await session.commit()

    # SQLite has no timezone-aware type and hands back naive datetimes.
    # Postgres TIMESTAMPTZ does not, so this normalisation is a test-only
    # concession to the in-memory database, not something the app does.
    events = {e.status: e.occurred_at.replace(tzinfo=UTC) for e in await timeline(session, order)}
    assert events[OrderStatus.ACCEPTED] == at(0.5)
    assert events[OrderStatus.DELIVERED] == at(41.25)
    for occurred_at in events.values():
        assert occurred_at < observed_at


async def test_materialise_backfills_a_long_gap_in_one_read(session):
    order = await _persist(session)
    await materialise(session, order, at(9999))
    await session.commit()
    assert len(await timeline(session, order)) == 5


async def test_materialise_is_idempotent(session):
    """Two concurrent track_order calls must not double-insert."""
    order = await _persist(session)
    await materialise(session, order, at(2))
    await session.commit()
    await materialise(session, order, at(2))
    await session.commit()

    count = await session.scalar(
        select(func.count()).select_from(OrderEvent).where(OrderEvent.order_id == order.id)
    )
    assert count == 3


async def test_repeated_reads_advance_without_rewriting_history(session):
    order = await _persist(session)
    await materialise(session, order, at(0.6))
    await session.commit()
    first = {e.status: e.occurred_at for e in await timeline(session, order)}

    await materialise(session, order, at(20))
    await session.commit()
    second = {e.status: e.occurred_at for e in await timeline(session, order)}

    assert len(first) == 2 and len(second) == 4
    for status, occurred_at in first.items():
        assert second[status] == occurred_at, "an earlier event must never move"


async def test_a_cancelled_order_stops_materialising(session):
    order = await _persist(session)
    await materialise(session, order, at(0.6))
    await session.commit()
    order.cancelled_at = at(0.7)
    await session.commit()

    await materialise(session, order, at(9999))
    await session.commit()
    assert len(await timeline(session, order)) == 2
