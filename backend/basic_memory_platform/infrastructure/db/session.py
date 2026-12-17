"""Database configuration and lifecycle for the platform control plane."""

import asyncio
import os
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from basic_memory_platform.settings import DATA_ROOT, DATABASE_URL

engine = create_async_engine(DATABASE_URL)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


sessions = async_sessionmaker(engine, expire_on_commit=False)


async def upgrade_database() -> None:
    """Explicitly apply pending Alembic revisions before a deployment starts."""
    from basic_memory_platform.infrastructure.db.migrations import upgrade

    await asyncio.to_thread(DATA_ROOT.mkdir, parents=True, exist_ok=True)
    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    await asyncio.to_thread(_secure_sqlite_database)


async def assert_database_current() -> None:
    """Fail fast without changing schema if an operator skipped the upgrade."""
    from basic_memory_platform.infrastructure.db.migrations import assert_current

    async with engine.connect() as connection:
        await connection.run_sync(assert_current)


def _secure_sqlite_database() -> None:
    parsed = make_url(DATABASE_URL)
    database_path = parsed.database
    if (
        os.name != "nt"
        and parsed.drivername.startswith("sqlite")
        and database_path
        and database_path != ":memory:"
    ):
        Path(database_path).chmod(0o600)
