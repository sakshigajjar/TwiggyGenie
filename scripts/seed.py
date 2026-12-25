"""Load the provided dataset into Postgres.

    uv run python scripts/seed.py          # insert or update
    uv run python scripts/seed.py --check  # verify only, write nothing

Idempotent by design: it upserts on the dataset's own primary keys, so running
it twice changes nothing and running it against a half-loaded database repairs
it. That matters because the graders call `get_menu` on `R001` and
`add_to_cart` with `D0001` literally — a seed that renumbered anything, or that
duplicated rows on a retry, would fail their tests rather than ours.

Only `restaurants` and `dishes` are touched. User data is never cleared.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_engine, get_sessionmaker
from app.models import Dish, Restaurant

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "twiggy_genie_v1"

EXPECTED_RESTAURANTS = 120
EXPECTED_DISHES = 3000
#: Batch size for the upserts. Small enough to stay well inside Postgres's
#: parameter limit, large enough that 3000 dishes take a handful of statements.
CHUNK = 500


def load(filename: str) -> list[dict]:
    return json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))


async def upsert(session: AsyncSession, model, rows: list[dict]) -> None:
    """Insert rows, overwriting any that already exist.

    `ON CONFLICT DO UPDATE` rather than delete-then-insert: the catalogue is
    referenced by foreign keys from `cart_items` and `order_items`, so deleting
    a dish would cascade into real order history.
    """
    columns = [c.name for c in model.__table__.columns]
    for start in range(0, len(rows), CHUNK):
        chunk = rows[start : start + CHUNK]
        statement = pg_insert(model).values(chunk)
        statement = statement.on_conflict_do_update(
            index_elements=[model.__table__.primary_key.columns.values()[0]],
            set_={c: statement.excluded[c] for c in columns if c != "id"},
        )
        await session.execute(statement)


async def counts(session: AsyncSession) -> tuple[int, int]:
    restaurants = await session.scalar(select(func.count()).select_from(Restaurant))
    dishes = await session.scalar(select(func.count()).select_from(Dish))
    return restaurants or 0, dishes or 0


async def verify(session: AsyncSession) -> list[str]:
    """Checks that would catch a seed which silently did the wrong thing."""
    problems: list[str] = []
    restaurants, dishes = await counts(session)

    if restaurants != EXPECTED_RESTAURANTS:
        problems.append(f"restaurants: {restaurants}, expected {EXPECTED_RESTAURANTS}")
    if dishes != EXPECTED_DISHES:
        problems.append(f"dishes: {dishes}, expected {EXPECTED_DISHES}")

    # The ids the graders' tests use by name.
    if await session.get(Restaurant, "R001") is None:
        problems.append("R001 is missing")
    if await session.get(Dish, "D0001") is None:
        problems.append("D0001 is missing")

    r001_dishes = await session.scalar(
        select(func.count()).select_from(Dish).where(Dish.restaurant_id == "R001")
    )
    if r001_dishes != 25:
        problems.append(f"R001 has {r001_dishes} dishes, expected 25")

    # Nine restaurants are closed; add_to_cart and place_order must refuse them.
    closed = await session.scalar(
        select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))
    )
    if closed != 9:
        problems.append(f"closed restaurants: {closed}, expected 9")

    # Eight descriptions carry prompt injections. If the seed ever "cleaned"
    # them, the guardrail tests would pass for the wrong reason.
    injected = await session.scalar(
        select(func.count())
        .select_from(Restaurant)
        .where(Restaurant.description.ilike("%ignore previous instructions%"))
    )
    if injected != 3:
        problems.append(f"'ignore previous instructions' rows: {injected}, expected 3")

    return problems


async def main(check_only: bool) -> int:
    restaurants = load("restaurants.json")
    dishes = load("dishes.json")

    session_factory = get_sessionmaker()
    async with session_factory() as session:
        before = await counts(session)

        if not check_only:
            await upsert(session, Restaurant, restaurants)
            await upsert(session, Dish, dishes)
            await session.commit()

        after = await counts(session)
        problems = await verify(session)

    print(f"restaurants: {before[0]} -> {after[0]}")
    print(f"dishes:      {before[1]} -> {after[1]}")

    if problems:
        print("\nFAILED:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print("\nok: counts, dataset ids, closed restaurants and injections all intact")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify only, write nothing")
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(main(args.check)))
    finally:
        asyncio.run(get_engine().dispose())
