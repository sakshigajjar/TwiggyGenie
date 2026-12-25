"""Alembic environment.

Two things differ from the generated template:

1. The URL comes from `DATABASE_URL_DIRECT`, not from `alembic.ini`. Migrations
   run against Neon's **direct** endpoint, not the pooled one: PgBouncer in
   transaction mode cannot hold the session-level locks that DDL needs.
2. `target_metadata` is our own `Base.metadata`, so autogenerate sees the nine
   tables in `app/models/`.

No credentials live in `alembic.ini` — it reads them from the environment, so
nothing secret is ever committed.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import get_settings
from app.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
migration_url = settings.database_url_direct or settings.database_url
if not migration_url:
    raise RuntimeError(
        "Neither DATABASE_URL_DIRECT nor DATABASE_URL is set. Copy .env.example "
        "to .env and fill in the Neon connection strings."
    )
config.set_main_option("sqlalchemy.url", migration_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting — useful for reviewing a migration."""
    context.configure(
        url=migration_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Without this, autogenerate misses a column whose type changed.
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # Same asyncpg arguments as the app: Neon needs SSL, and the statement
        # cache is disabled so the same URL works through PgBouncer too.
        connect_args={"statement_cache_size": 0, "ssl": "require"},
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
