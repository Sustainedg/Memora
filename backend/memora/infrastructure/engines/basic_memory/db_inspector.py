"""Controlled read-only queries over Basic Memory's own database tables."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from memora.domain.engine import VectorStats
from memora.infrastructure.engines.basic_memory import dialect

logger = logging.getLogger(__name__)


def _sqlite_registry(database_path: Path) -> list[tuple[int, str, str]] | None:
    """Read the engine project registry; None when the engine cannot report."""
    if not database_path.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as connection:
            return connection.execute(
                "SELECT id,external_id,path FROM project"
            ).fetchall()
    except sqlite3.Error as error:
        logger.warning("读取引擎项目登记失败（%s）", type(error).__name__)
        return None


async def _postgres_registry(
    database_url: str,
) -> list[tuple[int, str, str]] | None:
    import asyncpg

    try:
        connection = await asyncpg.connect(
            database_url.replace("postgresql+asyncpg://", "postgresql://", 1),
            timeout=10,
        )
    except (asyncpg.PostgresError, OSError):
        return None
    try:
        records = await connection.fetch(
            "SELECT id,external_id,path FROM project", timeout=10
        )
    except (asyncpg.PostgresError, OSError):
        return None
    finally:
        await connection.close()
    return [(row["id"], str(row["external_id"]), row["path"]) for row in records]


async def read_project_registry(
    storage: object, config: dict[str, object]
) -> list[tuple[int, str, str]] | None:
    """Read Basic Memory's project registry once, in a controlled read-only way."""
    if config.get("database_backend") == "postgres":
        url = config.get("database_url")
        if not isinstance(url, str) or not url:
            return None
        return await _postgres_registry(url)
    database = storage.database  # type: ignore[attr-defined]
    return await asyncio.to_thread(_sqlite_registry, database)


def _sqlite_vector_counts(
    database: Path, memory_project_id: str
) -> tuple[int, int] | None:
    """Count vector chunks of one project; None when the engine cannot report."""
    if not database.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        ) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not {"project", "search_vector_chunks"} <= tables:
                return None
            columns = {
                row[1]: row[2].upper()
                for row in connection.execute("PRAGMA table_info(search_vector_chunks)")
            }
            if "project_id" not in columns:
                return None
            project_join = dialect.sqlite_project_join(columns["project_id"])
            row = connection.execute(
                "SELECT count(*), coalesce(sum(s.embedding_status='ready'), 0) "
                f"FROM search_vector_chunks s JOIN project p ON {project_join} "
                "WHERE p.external_id=?",
                (memory_project_id,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return (0, 0)
    return (int(row[0]), int(row[1]))


async def _postgres_vector_counts(
    database_url: str, memory_project_id: str
) -> VectorStats:
    import asyncpg

    try:
        connection = await asyncpg.connect(
            database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        )
    except (asyncpg.PostgresError, OSError):
        return VectorStats.unknown()
    try:
        if not await connection.fetchval("SELECT to_regclass('public.project')"):
            return VectorStats.unknown()
        project_db_id = await connection.fetchval(
            "SELECT id FROM project WHERE external_id=$1", memory_project_id
        )
        if project_db_id is None or not await connection.fetchval(
            "SELECT to_regclass('public.search_vector_chunks')"
        ):
            return VectorStats.unknown()
        project_column_type = await connection.fetchval(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='search_vector_chunks' "
            "AND column_name='project_id'"
        )
        if not project_column_type:
            return VectorStats.unknown()
        project_filter_value = dialect.postgres_project_filter_value(
            project_column_type, project_db_id, memory_project_id
        )
        total, ready = await connection.fetchrow(
            "SELECT count(*), count(*) FILTER (WHERE embedding_status='ready') "
            "FROM search_vector_chunks WHERE project_id=$1",
            project_filter_value,
        )
    except (asyncpg.PostgresError, OSError):
        return VectorStats.unknown()
    finally:
        await connection.close()
    return VectorStats.known(int(total), int(ready))


async def vector_stats(
    storage: object, config: dict[str, object], external_id: str | None
) -> VectorStats:
    """Count vector chunks for one mapped project, unknown when unreadable."""
    if not external_id:
        return VectorStats.unknown()
    if config.get("database_backend") == "postgres":
        url = config.get("database_url")
        if not isinstance(url, str) or not url:
            return VectorStats.unknown()
        return await _postgres_vector_counts(url, external_id)
    database = storage.database  # type: ignore[attr-defined]
    counted = await asyncio.to_thread(_sqlite_vector_counts, database, external_id)
    if counted is None:
        return VectorStats.unknown()
    return VectorStats.known(*counted)
