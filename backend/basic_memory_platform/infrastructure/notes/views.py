"""Read-only Project-scoped views over isolated Basic Memory data."""

import asyncio
import heapq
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
    project_root: Path | None,
    memory_project_id: str | None,
    include_previews: bool = True,
) -> dict[str, object]:
    config_dir = home / "config"
    database = config_dir / "memory.db"
    note_files = safe_markdown_files(project_root) if project_root else []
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

    safe_root = project_root.resolve() if project_root else home
    storage_bytes = (
        sum(
            file.stat().st_size
            for file in project_root.rglob("*")
            if file.is_file()
            and not file.is_symlink()
            and file.resolve().is_relative_to(safe_root)
        )
        if project_root and project_root.exists()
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
    vectors_only: bool = False,
) -> dict[str, object]:
    root = (
        None
        if vectors_only
        else await asyncio.to_thread((project_root or home / "notes").resolve)
    )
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
    bindings = await resolve_project_bindings(home, {project_root})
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


def _sqlite_registry(database_path: Path) -> list[tuple[int, str, str]]:
    if not database_path.is_file():
        return []
    try:
        with closing(
            sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)
        ) as connection:
            return connection.execute(
                "SELECT id,external_id,path FROM project"
            ).fetchall()
    except sqlite3.Error:
        return []


async def resolve_project_bindings(
    home: Path, roots: set[Path]
) -> dict[Path, tuple[str, int]]:
    """Read routing metadata once per request, never note content."""
    try:
        config = await workspace_configs.read(home)
    except (OSError, ValueError):
        return {}
    if config.get("database_backend") == "postgres":
        import asyncpg

        url = config.get("database_url")
        if not isinstance(url, str) or not url:
            return {}
        try:
            connection = await asyncpg.connect(
                url.replace("postgresql+asyncpg://", "postgresql://", 1), timeout=10
            )
            try:
                records = await connection.fetch(
                    "SELECT id,external_id,path FROM project", timeout=10
                )
                rows = [(r["id"], str(r["external_id"]), r["path"]) for r in records]
            finally:
                await connection.close()
        except (asyncpg.PostgresError, OSError):
            return {}
    else:
        rows = await asyncio.to_thread(_sqlite_registry, home / "config" / "memory.db")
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


async def workspace_graph(
    home: Path, project_root: Path | None = None
) -> dict[str, list[dict[str, object]]]:
    root = await asyncio.to_thread((project_root or home / "notes").resolve)
    return await asyncio.to_thread(_graph, root)
