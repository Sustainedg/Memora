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

from memora.domain.projects import INITIAL_PROJECT_NAME
from memora.infrastructure.config import WorkspaceConfigStore
from memora.infrastructure.db.models import User
from memora.infrastructure.deployment import (
    Deployment,
    PendingInstallation,
    private_write,
    read_pending,
)
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    SharedEngineStorage,
    UserStorage,
    ensure_initial_project_directory,
    ensure_shared_layout,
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
        journal = RuntimeEnvironments.for_root(root).provision_journal
        target = parsed.render_as_string(hide_password=True)
        if await asyncio.to_thread(journal.exists):
            record = json.loads(await asyncio.to_thread(journal.read_text, "utf8"))
            if record["target"] != target:
                raise OccupiedDatabase
        else:
            record = {"target": target, "name": "memora_" + secrets.token_hex(16)}
        name = record["name"]
        if not re.fullmatch(r"memora_[a-f0-9]{32}", name):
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


async def finish_installation(root: Path, record: PendingInstallation) -> None:
    """Create the files that the committed platform rows point at.

    The step is idempotent, so an installation that was interrupted after its
    rows were committed can be finished without touching existing settings.
    """
    store = WorkspaceConfigStore()
    storage = UserStorage.for_owner(root, record.admin_id)
    project_root = storage.project_root(INITIAL_PROJECT_NAME)
    await asyncio.to_thread(
        ensure_initial_project_directory, storage, INITIAL_PROJECT_NAME
    )
    if not await asyncio.to_thread(storage.config_file.exists):
        await store.initialize(storage, project_root, {})
    shared = SharedEngineStorage.for_root(root)
    await asyncio.to_thread(ensure_shared_layout, shared)
    if not await asyncio.to_thread(shared.config_file.exists):
        database = await shared_database(root, record.database_url)
        await store.initialize(shared, shared.main_root, database)
    else:
        await store.sync_project_registry(
            shared, [], shared=True, reset=True, main_root=shared.main_root
        )
    await store.update(shared, record.engine)


async def recover_publication(root: Path) -> bool:
    """Finish an installation that was interrupted while publishing."""
    pending = root / "deployment.pending"
    if not await asyncio.to_thread(pending.exists):
        return False
    record = await asyncio.to_thread(read_pending, pending)
    saved = Deployment(
        secret=record.secret,
        database_url=record.database_url,
        admin_id=record.admin_id,
    )
    engine = initial_engine(root, saved)
    try:
        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda conn: inspect(conn).get_table_names()
            )
            if not tables:
                # Nothing was committed, so the record is discarded and the
                # installation starts over without inheriting a half state.
                await asyncio.to_thread(pending.unlink, True)
                return False
            if "user_account" not in tables or not await connection.scalar(
                select(User.is_admin).where(User.id == saved.admin_id)
            ):
                raise OccupiedDatabase
    finally:
        await engine.dispose()
    await finish_installation(root, record)
    await asyncio.to_thread(
        private_write, root / "deployment.json", saved.model_dump_json()
    )
    await asyncio.to_thread(pending.unlink, True)
    return True
