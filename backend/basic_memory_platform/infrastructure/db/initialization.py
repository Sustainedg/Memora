"""Create only empty platform databases and recover an interrupted publication."""

import asyncio
import json
import re
import secrets
from pathlib import Path

import asyncpg
from sqlalchemy import inspect, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.deployment import (
    Deployment,
    private_write,
    read_deployment,
)


class OccupiedDatabase(Exception):
    pass


def initial_engine(root: Path, deployment: Deployment) -> AsyncEngine:
    url = deployment.database_url or URL.create(
        "sqlite+aiosqlite", database=str(root / "platform.db")
    )
    return create_async_engine(url, connect_args={"timeout": 8})


async def shared_database(root: Path, url: str | None) -> dict[str, str]:
    if not url:
        return {"database_backend": "sqlite"}
    parsed = make_url(url)
    connection = await asyncpg.connect(
        host=parsed.host,
        port=parsed.port,
        user=parsed.username,
        password=parsed.password,
        database=parsed.database,
        timeout=8,
        command_timeout=10,
    )
    try:
        journal = root / "engine-provision.json"
        target = parsed.render_as_string(hide_password=True)
        if await asyncio.to_thread(journal.exists):
            record = json.loads(await asyncio.to_thread(journal.read_text, "utf8"))
            if record["target"] != target:
                raise OccupiedDatabase
        else:
            record = {"target": target, "name": "bmp_" + secrets.token_hex(16)}
        name = record["name"]
        if not re.fullmatch(r"bmp_[a-f0-9]{32}", name):
            raise OccupiedDatabase

        async def owned_oid(database: str) -> int | None:
            row = await connection.fetchrow(
                "SELECT oid, datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user) AS owned FROM pg_database WHERE datname=$1",
                database,
            )
            if row and not row["owned"]:
                raise OccupiedDatabase
            return row["oid"] if row else None

        final = await owned_oid("basic_memory_shared")
        if final is not None:
            if record.get("oid") != final:
                raise OccupiedDatabase
        else:
            await asyncio.to_thread(private_write, journal, json.dumps(record))
            oid = await owned_oid(name)
            if oid is None:
                if "oid" in record:
                    raise OccupiedDatabase
                await connection.execute(f'CREATE DATABASE "{name}"')
                oid = await owned_oid(name)
            if not oid or record.get("oid", oid) != oid:
                raise OccupiedDatabase
            record["oid"] = oid
            await asyncio.to_thread(private_write, journal, json.dumps(record))
            await connection.execute(
                f'ALTER DATABASE "{name}" RENAME TO basic_memory_shared'
            )
    finally:
        await connection.close(timeout=5)
    return {
        "database_backend": "postgres",
        "database_url": parsed.set(database="basic_memory_shared").render_as_string(
            hide_password=False
        ),
    }


async def recover_publication(root: Path) -> bool:
    pending = root / "deployment.pending"
    if not await asyncio.to_thread(pending.exists):
        return False
    saved = await asyncio.to_thread(read_deployment, pending)
    engine = initial_engine(root, saved)
    try:
        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda conn: inspect(conn).get_table_names()
            )
            if not tables:
                return False
            if "user_account" not in tables or not await connection.scalar(
                select(User.is_admin).where(User.id == saved.admin_id)
            ):
                raise OccupiedDatabase
    finally:
        await engine.dispose()
    await asyncio.to_thread(pending.replace, root / "deployment.json")
    return True
