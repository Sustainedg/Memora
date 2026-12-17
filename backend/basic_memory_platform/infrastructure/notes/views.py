"""Read-only Project-scoped views over isolated Basic Memory data."""

import asyncio
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from basic_memory_platform.infrastructure.config import workspace_configs

WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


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
    home: Path,
    project_root: Path,
    memory_project_id: str | None,
    include_previews: bool = True,
) -> dict[str, object]:
    config_dir = home / "config"
    database = config_dir / "memory.db"
    note_files = safe_markdown_files(project_root)
    vectors_total = 0
    vectors_ready = 0
    note_files.sort(key=lambda file: file.stat().st_mtime_ns, reverse=True)
    previews = [
        {
            "path": file.relative_to(project_root).as_posix(),
            "modified": int(file.stat().st_mtime * 1000),
            "preview": file.read_text("utf-8", errors="replace")[:800],
        }
        for file in (note_files[:5] if include_previews else [])
    ]

    if database.is_file() and memory_project_id:
        with closing(
            sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        ) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if {"project", "search_vector_chunks"} <= tables:
                columns = {
                    row[1]: row[2].upper()
                    for row in connection.execute(
                        "PRAGMA table_info(search_vector_chunks)"
                    )
                }
                if "project_id" in columns:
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
                    vectors_total, vectors_ready = row or (0, 0)

    safe_root = project_root.resolve()
    storage_bytes = (
        sum(
            file.stat().st_size
            for file in project_root.rglob("*")
            if file.is_file()
            and not file.is_symlink()
            and file.resolve().is_relative_to(safe_root)
        )
        if project_root.exists()
        else 0
    )
    return {
        "notes": len(note_files),
        "storage_bytes": storage_bytes,
        "vectors": {
            "total": int(vectors_total),
            "ready": int(vectors_ready),
            "pending": int(vectors_total - vectors_ready),
        },
        "previews": previews,
    }


async def workspace_summary(
    home: Path,
    project_root: Path | None = None,
    memory_project_id: str | None = None,
    *,
    include_previews: bool = True,
) -> dict[str, object]:
    root = await asyncio.to_thread((project_root or home / "notes").resolve)
    summary = await asyncio.to_thread(
        _summary, home, root, memory_project_id, include_previews
    )
    config = await workspace_configs.read(home)
    if config:
        summary["database_backend"] = config.get("database_backend", "sqlite")
        database_url = config.get("database_url")
        if (
            config.get("database_backend") == "postgres"
            and isinstance(database_url, str)
            and database_url
        ):
            import asyncpg

            connection = await asyncpg.connect(
                database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
            )
            try:
                if memory_project_id and await connection.fetchval(
                    "SELECT to_regclass('public.project')"
                ):
                    project_db_id = await connection.fetchval(
                        "SELECT id FROM project WHERE external_id=$1", memory_project_id
                    )
                    if project_db_id is not None and await connection.fetchval(
                        "SELECT to_regclass('public.search_vector_chunks')"
                    ):
                        project_column_type = await connection.fetchval(
                            "SELECT data_type FROM information_schema.columns "
                            "WHERE table_schema='public' AND table_name='search_vector_chunks' "
                            "AND column_name='project_id'"
                        )
                        if project_column_type:
                            project_filter_value = (
                                project_db_id
                                if project_column_type
                                in {"integer", "bigint", "smallint"}
                                else memory_project_id
                            )
                            total, ready = await connection.fetchrow(
                                "SELECT count(*), count(*) FILTER (WHERE embedding_status='ready') "
                                "FROM search_vector_chunks WHERE project_id=$1",
                                project_filter_value,
                            )
                            summary["vectors"] = {
                                "total": int(total),
                                "ready": int(ready),
                                "pending": int(total - ready),
                            }
            finally:
                await connection.close()
    return summary


async def resolve_basic_memory_project_id(home: Path, project_root: Path) -> str | None:
    """Resolve a configured local path to Basic Memory's stable external UUID."""
    config: dict[str, object]
    try:
        config = await workspace_configs.read(home)
    except (OSError, ValueError):
        return None
    database_path = home / "config" / "memory.db"
    if (
        config.get("database_backend") == "postgres"
        and isinstance(config.get("database_url"), str)
        and config.get("database_url")
    ):
        import asyncpg

        database_url = config["database_url"]
        if not isinstance(database_url, str):
            return None
        connection = await asyncpg.connect(
            database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        )
        try:
            if not await connection.fetchval("SELECT to_regclass('public.project')"):
                return None
            records = await connection.fetch("SELECT external_id, path FROM project")
            resolved_root = await asyncio.to_thread(project_root.resolve)
            matches = []
            for record in records:
                if await asyncio.to_thread(
                    _same_resolved_path, record["path"], resolved_root
                ):
                    matches.append(str(record["external_id"]))
            return matches[0] if len(matches) == 1 else None
        finally:
            await connection.close()
    return await asyncio.to_thread(
        _resolve_sqlite_project_id, database_path, project_root
    )


def _same_resolved_path(raw: str, expected: Path) -> bool:
    try:
        return Path(raw).resolve() == expected
    except (OSError, RuntimeError):
        return False


def _resolve_sqlite_project_id(database_path: Path, project_root: Path) -> str | None:
    if not database_path.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True)
        ) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "project" not in tables:
                return None
            matches = []
            for external_id, path in connection.execute(
                "SELECT external_id, path FROM project"
            ):
                try:
                    if Path(path).resolve() == project_root.resolve():
                        matches.append(str(external_id))
                except (OSError, RuntimeError):
                    continue
            return matches[0] if len(matches) == 1 else None
    except sqlite3.Error:
        return None
    return None


def _graph(notes_dir: Path) -> dict[str, list[dict[str, object]]]:
    """Build one Project's Markdown wikilink graph."""
    files = safe_markdown_files(notes_dir)
    if not files:
        return {"nodes": [], "edges": []}
    by_title = {path.stem.casefold(): path for path in files}
    by_path = {
        path.relative_to(notes_dir).with_suffix("").as_posix().casefold(): path
        for path in files
    }
    nodes = []
    edges = set()
    for path in files:
        relative = path.relative_to(notes_dir).as_posix()
        content = path.read_text("utf-8", errors="replace")
        nodes.append({"id": relative, "title": path.stem, "path": relative, "links": 0})
        for target in WIKILINK.findall(content):
            destination = by_path.get(target.strip().casefold()) or by_title.get(
                target.strip().casefold()
            )
            if destination:
                edges.add((relative, destination.relative_to(notes_dir).as_posix()))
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


async def workspace_graph(
    home: Path, project_root: Path | None = None
) -> dict[str, list[dict[str, object]]]:
    root = await asyncio.to_thread((project_root or home / "notes").resolve)
    return await asyncio.to_thread(_graph, root)
