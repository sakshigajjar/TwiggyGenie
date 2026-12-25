"""Async engine and session.

Two settings here are not style choices, they are what makes this work on
Vercel in front of Neon's pooled endpoint:

`poolclass=NullPool`
    Neon's `-pooler` host is PgBouncer; it already pools. A second pool inside
    each serverless instance would multiply connections by the number of warm
    instances and exhaust the limit under any real concurrency.

`prepared_statement_cache_size=0`
    PgBouncer in transaction mode hands a different backend connection to each
    transaction, so asyncpg's cached prepared statements go looking for
    statements that were never prepared on that backend. The failure is an
    intermittent `DuplicatePreparedStatementError` under concurrency — the
    worst kind, because it passes every local test.

The engine is built on first use rather than at import. Importing this module
must never require a database URL, so the tests and the dataset scripts can
import application code without one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    """One engine per process, created the first time it is needed."""
    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and fill in the "
            "Neon pooled connection string."
        )
    return create_async_engine(
        settings.database_url,
        poolclass=NullPool,
        # `statement_cache_size` is asyncpg's own keyword and is what actually
        # disables the cache. (SQLAlchemy exposes a dialect-level
        # `prepared_statement_cache_size` via the URL query string; passing
        # that name here instead reaches asyncpg.connect() as an unknown
        # keyword and raises at connect time.)
        #
        # `ssl="require"` replaces Neon's `sslmode=require&channel_binding=...`
        # query params, which asyncpg does not parse.
        connect_args={"statement_cache_size": 0, "ssl": "require"},
        echo=False,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, always closed.

    Commits are explicit in the service layer. A dependency that commits for
    you hides the transaction boundary, and the transaction boundary is where
    the confirmation-id guarantees live.
    """
    async with get_sessionmaker()() as session:
        yield session
