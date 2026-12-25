"""Test fixtures.

Tests run against in-memory SQLite, not Postgres. The schema is portable on
purpose — JSON columns instead of Postgres ARRAYs, no server-side enum types —
so the whole suite runs in a second with no network and no credentials, which
matters when the alternative is a cold Neon compute on every CI run.

The two places that genuinely depend on Postgres semantics — the atomic
`UPDATE ... WHERE consumed_at IS NULL RETURNING` in the confirmation consume,
and concurrent `place_order` — get their own tests against the real database
later. Those are the ones where SQLite would lie to us.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import get_session
from app.main import app as fastapi_app
from app.models import Base


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """A fresh, empty database per test."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """The real FastAPI app, wired to the test session.

    Overriding `get_session` rather than the engine means the routes under
    test are the routes that ship — only the database underneath is swapped.
    The test holds the same session the request does, so it can assert on
    rows the endpoint just wrote without a second connection.
    """

    async def override() -> AsyncIterator[AsyncSession]:
        yield session

    fastapi_app.dependency_overrides[get_session] = override
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    fastapi_app.dependency_overrides.clear()


@pytest.fixture
def restaurant_row() -> dict:
    """R001 exactly as the dataset has it."""
    return {
        "id": "R001",
        "name": "Chaat Hub 1",
        "city": "Bengaluru",
        "cuisine": "South Indian",
        "description": "South Indian favourites in Bengaluru, cooked fresh.",
        "lat": 13.04221,
        "lng": 77.61355,
        "rating": 4.7,
        "open_hours": "10:00-23:00",
        "is_open": True,
        "price_band": 2,
    }


@pytest.fixture
def dish_row() -> dict:
    """D0001 exactly as the dataset has it."""
    return {
        "id": "D0001",
        "restaurant_id": "R001",
        "name": "Mysore Masala Dosa",
        "veg_type": "veg",
        "jain_friendly": False,
        "spice_level": 4,
        "allergens": [],
        "price": 343,
        "prep_minutes": 10,
        "rating": 4.1,
    }
