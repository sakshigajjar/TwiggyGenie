"""The order lifecycle, derived rather than scheduled.

Decision D10. There is no background worker, and that is forced rather than
chosen: `pg_cron` runs on Neon only while the compute is awake and the Free
plan cannot disable scale-to-zero, while Vercel Schedules fire at most every
15 minutes on Hobby. Neither can drive a five-state lifecycle.

So the status is a pure function of elapsed time, and reads materialise it.
`schedule_for` and `status_at` take `now` as an argument and touch nothing
else, which is what makes the whole thing testable with a fake clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.order import Order, OrderEvent
from app.schemas.enums import CANCELLABLE_STATUSES, OrderStatus


def as_utc(value: datetime) -> datetime:
    """Attach UTC to a naive timestamp.

    Postgres `TIMESTAMPTZ` hands back timezone-aware datetimes; SQLite, which
    the tests use, has no such type and hands back naive ones. Everything the
    database stores is UTC either way, so normalising here keeps the arithmetic
    below correct on both rather than scattering tzinfo checks through it.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def schedule_for(prep_minutes: int, travel_minutes: int) -> list[tuple[OrderStatus, float]]:
    """Every transition and how many simulated minutes after `placed_at` it happens.

    Returned in order, cumulative from placement. The two short stages are
    constants; cooking and the ride come from the order itself, so a slow
    kitchen really does sit in PREPARING for longer.
    """
    settings = get_settings()
    to_accepted = settings.stage_placed_to_accepted
    to_preparing = to_accepted + settings.stage_accepted_to_preparing
    to_out = to_preparing + prep_minutes
    to_delivered = to_out + travel_minutes
    return [
        (OrderStatus.PLACED, 0.0),
        (OrderStatus.ACCEPTED, to_accepted),
        (OrderStatus.PREPARING, to_preparing),
        (OrderStatus.OUT_FOR_DELIVERY, to_out),
        (OrderStatus.DELIVERED, to_delivered),
    ]


def elapsed_simulated_minutes(placed_at: datetime, now: datetime) -> float:
    """Real time since placement, scaled by SIM_SPEED.

    SIM_SPEED only stretches the clock; the stage durations stay in real-world
    minutes. At the default of 60, one real second is one simulated minute, so
    a 41-minute delivery completes in about 41 real seconds.
    """
    real_minutes = (as_utc(now) - as_utc(placed_at)).total_seconds() / 60.0
    return real_minutes * get_settings().sim_speed


def reached_transitions(order: Order, now: datetime) -> list[tuple[OrderStatus, datetime]]:
    """Transitions that should already have happened, with their real timestamps.

    `occurred_at` is computed back from the schedule, not taken from `now`, so
    a read at 10:31 records a transition that happened at 10:27 as having
    happened at 10:27. That is the thing a scheduler cannot do.
    """
    elapsed = elapsed_simulated_minutes(order.placed_at, now)
    sim_speed = get_settings().sim_speed
    reached = []
    for status, offset in schedule_for(order.prep_minutes, order.travel_minutes):
        if offset > elapsed:
            break
        real_offset = timedelta(minutes=offset / sim_speed)
        reached.append((status, as_utc(order.placed_at) + real_offset))
    return reached


def status_at(order: Order, now: datetime) -> OrderStatus:
    """The order's status at `now`. Pure; the only branch out is cancellation."""
    if order.cancelled_at is not None:
        return OrderStatus.CANCELLED
    reached = reached_transitions(order, now)
    return reached[-1][0] if reached else OrderStatus.PLACED


def eta_remaining_minutes(order: Order, now: datetime) -> int:
    """Simulated minutes until DELIVERED, floored at zero."""
    if order.cancelled_at is not None:
        return 0
    total = schedule_for(order.prep_minutes, order.travel_minutes)[-1][1]
    remaining = total - elapsed_simulated_minutes(order.placed_at, now)
    return max(0, round(remaining))


def can_cancel(status: OrderStatus) -> bool:
    """D14: once a kitchen starts cooking, it is too late."""
    return status in CANCELLABLE_STATUSES


async def materialise(session: AsyncSession, order: Order, now: datetime | None = None) -> None:
    """Write any transitions that have happened but are not yet recorded.

    Called by `track_order` and by the SSE stream. Idempotent: the composite
    primary key `(order_id, status)` means a row already present is skipped,
    so two concurrent calls cannot double-insert and a long gap between reads
    simply backfills on the next one.

    Inserts are done one at a time against the already-loaded event set rather
    than with a dialect-specific upsert, so the same code runs on Postgres and
    on the SQLite the tests use.
    """
    now = now or datetime.now(UTC)
    if order.cancelled_at is not None:
        return

    existing = set(
        await session.scalars(select(OrderEvent.status).where(OrderEvent.order_id == order.id))
    )
    for status, occurred_at in reached_transitions(order, now):
        if status not in existing:
            session.add(OrderEvent(order_id=order.id, status=status, occurred_at=occurred_at))


async def timeline(session: AsyncSession, order: Order) -> list[OrderEvent]:
    """Recorded transitions, oldest first. Call `materialise` before this."""
    rows = await session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.occurred_at)
    )
    return list(rows)
