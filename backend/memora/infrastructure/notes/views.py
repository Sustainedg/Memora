"""Read-only Project-scoped views over isolated Basic Memory data."""

import asyncio
import heapq
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Protocol

from memora.infrastructure.config import workspace_configs

logger = logging.getLogger(__name__)

WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def known_vector_counts(total: int, ready: int) -> dict[str, object]:
    """Report counted vector chunks."""
    return {
        "total": int(total),
        "ready": int(ready),
        "pending": int(total - ready),
        "available": True,
    }


def unknown_vector_counts() -> dict[str, object]:
    """Report that the statistics could not be read instead of faking zeros."""
    return {"total": None, "ready": None, "pending": None, "available": False}


def registry_key(raw: str) -> str:
    """Normalize one engine path so registrations can be compared exactly."""
    return os.path.normcase(str(Path(raw).resolve()))


class ViewStorage(Protocol):
    """Explicit storage paths for the engine that owns one Workspace's data."""

    config_file: Path
    database: Path


def safe_markdown_files(notes_dir: Path) -> list[Path]:
    if not notes_dir.is_dir():
        return []
    safe_root = notes_dir.resolve()
    return sorted(
        file
        for file in notes_dir.rglob("*.md")
        if not file.is_symlink()
        and file.is_file()
        and file.resolve().is_relative_to(safe_root)
    )


def _summary(
    storage: ViewStorage,
    project_root: Path | None,
    memory_project_id: str | None,
    include_previews: bool = True,
    *,
    scan_notes: bool = True,
) -> dict[str, object]:
    database = storage.database
    note_files = safe_markdown_files(project_root) if project_root else []
    if not memory_project_id:
        # Without a confirmed engine mapping the statistics are unknown, and
        # must never be presented as an empty index.
        vectors = unknown_vector_counts()
    else:
        counted = _sqlite_vector_counts(database, memory_project_id)
        vectors = (
            known_vector_counts(*counted)
            if counted is not None
            else unknown_vector_counts()
        )
    note_files.sort(key=lambda file: file.stat().st_mtime_ns, reverse=True)
    previews = [
        {
            "path": file.relative_to(project_root).as_posix(),
            "modified": int(file.stat().st_mtime * 1000),
            "preview": file.read_text("utf-8", errors="replace")[:800],
        }
        for file in (note_files[:5] if include_previews and project_root else [])
    ]

    safe_root = project_root.resolve() if project_root else None
    storage_bytes = (
        sum(
            file.stat().st_size
            for file in project_root.rglob("*")
            if file.is_file()
            and not file.is_symlink()
            and file.resolve().is_relative_to(safe_root)
        )
        if scan_notes and project_root and project_root.exists()
        else 0
    )
    return {
        "notes": len(note_files) if scan_notes else None,
        "storage_bytes": storage_bytes if scan_notes else None,
        "vectors": vectors,
        "previews": previews,
    }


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
            project_join = (
                "p.id=s.project_id"
                if "INT" in columns["project_id"]
                else "p.external_id=s.project_id"
            )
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


async def workspace_summary(
    storage: ViewStorage,
    project_root: Path | None = None,
    memory_project_id: str | None = None,
    *,
    include_previews: bool = True,
    vectors_only: bool = False,
) -> dict[str, object]:
    """Summarize one authorized Project root; never infer a default notes path."""
    scan_notes = not vectors_only
    root = (
        await asyncio.to_thread(project_root.resolve)
        if scan_notes and project_root is not None
        else None
    )
    summary = await asyncio.to_thread(
        _summary,
        storage,
        root,
        memory_project_id,
        include_previews,
        scan_notes=scan_notes,
    )
    config = await workspace_configs.read(storage)
    if config:
        summary["database_backend"] = config.get("database_backend", "sqlite")
        database_url = config.get("database_url")
        if (
            config.get("database_backend") == "postgres"
            and isinstance(database_url, str)
            and database_url
        ):
            summary["vectors"] = await _postgres_vector_counts(
                database_url, memory_project_id
            )
    return summary


async def _postgres_vector_counts(
    database_url: str, memory_project_id: str | None
) -> dict[str, object]:
    """Count vector chunks from the Postgres engine; unknown when unreadable."""
    import asyncpg

    if not memory_project_id:
        return unknown_vector_counts()
    try:
        connection = await asyncpg.connect(
            database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        )
    except (asyncpg.PostgresError, OSError):
        return unknown_vector_counts()
    try:
        if not await connection.fetchval("SELECT to_regclass('public.project')"):
            return unknown_vector_counts()
        project_db_id = await connection.fetchval(
            "SELECT id FROM project WHERE external_id=$1", memory_project_id
        )
        if project_db_id is None or not await connection.fetchval(
            "SELECT to_regclass('public.search_vector_chunks')"
        ):
            return unknown_vector_counts()
        project_column_type = await connection.fetchval(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='search_vector_chunks' "
            "AND column_name='project_id'"
        )
        if not project_column_type:
            return unknown_vector_counts()
        project_filter_value = (
            project_db_id
            if project_column_type in {"integer", "bigint", "smallint"}
            else memory_project_id
        )
        total, ready = await connection.fetchrow(
            "SELECT count(*), count(*) FILTER (WHERE embedding_status='ready') "
            "FROM search_vector_chunks WHERE project_id=$1",
            project_filter_value,
        )
    except (asyncpg.PostgresError, OSError):
        return unknown_vector_counts()
    finally:
        await connection.close()
    return known_vector_counts(int(total), int(ready))


async def resolve_basic_memory_project_id(
    storage: ViewStorage, project_root: Path
) -> str | None:
    """Resolve a configured local path to Basic Memory's stable external UUID."""
    bindings = await resolve_project_bindings(storage, {project_root})
    return bindings[project_root][0] if project_root in bindings else None


def _match_projects(
    rows: list[tuple[int, str, str]], roots: set[Path]
) -> dict[Path, tuple[str, int]]:
    expected = {root.resolve(): root for root in roots}
    matches: dict[Path, tuple[str, int]] = {}
    for internal, external, raw in rows:
        try:
            root = expected.get(Path(raw).resolve())
        except (OSError, RuntimeError, ValueError):
            continue
        if root is None:
            continue
        if root in matches or type(internal) is not int or internal <= 0:
            return {}
        matches[root] = (str(external), internal)
    return matches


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


async def read_project_registry(
    storage: ViewStorage,
) -> list[tuple[int, str, str]] | None:
    """Read Basic Memory's project registry once, in a controlled read only way."""
    try:
        config = await workspace_configs.read(storage)
    except (OSError, ValueError):
        return None
    if config.get("database_backend") == "postgres":
        url = config.get("database_url")
        if not isinstance(url, str) or not url:
            return None
        import asyncpg

        try:
            connection = await asyncpg.connect(
                url.replace("postgresql+asyncpg://", "postgresql://", 1), timeout=10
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
    return await asyncio.to_thread(_sqlite_registry, storage.database)


async def resolve_project_bindings(
    storage: ViewStorage, roots: set[Path]
) -> dict[Path, tuple[str, int]]:
    """Read routing metadata once per request, never note content."""
    rows = await read_project_registry(storage)
    if rows is None:
        return {}
    return await asyncio.to_thread(_match_projects, rows, roots)


def _graph(notes_dir: Path) -> dict[str, list[dict[str, object]]]:
    """Build one Project's Markdown wikilink graph."""
    return _file_graph(notes_dir, safe_markdown_files(notes_dir))


def project_activity(root: Path) -> tuple[int, int, list[tuple[int, str]]]:
    """Count resolved directed links using the same files as the graph."""
    files = safe_markdown_files(root)
    edges = _resolved_edges(root, files)
    recent = heapq.nlargest(
        6,
        (
            (int(file.stat().st_mtime * 1000), file.relative_to(root).as_posix())
            for file in files
        ),
    )
    return len(files), len(edges), recent


def _resolved_edges(notes_dir: Path, files: list[Path]) -> set[tuple[str, str]]:
    by_title = {path.stem.casefold(): path for path in files}
    by_path = {
        path.relative_to(notes_dir).with_suffix("").as_posix().casefold(): path
        for path in files
    }
    edges = set()
    for path in files:
        relative = path.relative_to(notes_dir).as_posix()
        content = path.read_text("utf-8", errors="replace")
        for target in WIKILINK.findall(content):
            destination = by_path.get(target.strip().casefold()) or by_title.get(
                target.strip().casefold()
            )
            if destination:
                edges.add((relative, destination.relative_to(notes_dir).as_posix()))
    return edges


def _file_graph(
    notes_dir: Path, files: list[Path]
) -> dict[str, list[dict[str, object]]]:
    edges = _resolved_edges(notes_dir, files)
    nodes = []
    for path in files:
        relative = path.relative_to(notes_dir).as_posix()
        nodes.append({"id": relative, "title": path.stem, "path": relative, "links": 0})
    counts = {node["id"]: 0 for node in nodes}
    for source, target in edges:
        counts[source] += 1
        counts[target] += 1
    for node in nodes:
        node["links"] = counts[node["id"]]
    return {
        "nodes": nodes,
        "edges": [
            {"source": source, "target": target} for source, target in sorted(edges)
        ],
    }


async def workspace_graph(project_root: Path) -> dict[str, list[dict[str, object]]]:
    """Build the graph of one explicit, authorized Project root."""
    root = await asyncio.to_thread(project_root.resolve)
    return await asyncio.to_thread(_graph, root)
