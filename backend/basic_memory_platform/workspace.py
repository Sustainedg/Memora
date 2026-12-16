"""Read-only views over each user's isolated Basic Memory data files."""

import asyncio
import re
import sqlite3
from contextlib import closing
from pathlib import Path

WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def _summary(home: Path) -> dict[str, object]:
    config_dir = home / "config"
    notes_dir = home / "notes"
    database = config_dir / "memory.db"
    note_count = 0
    vectors_total = 0
    vectors_ready = 0
    previews: list[dict[str, str]] = []
    if database.is_file():
        with closing(
            sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        ) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "entity" in tables:
                note_count = int(
                    connection.execute(
                        "SELECT count(*) FROM entity WHERE content_type='text/markdown'"
                    ).fetchone()[0]
                )
            if "search_vector_chunks" in tables:
                vectors_total, vectors_ready = connection.execute(
                    "SELECT count(*), coalesce(sum(embedding_status='ready'), 0) FROM search_vector_chunks"
                ).fetchone()
    if notes_dir.exists():
        safe_notes = notes_dir.resolve()
        for file in sorted(notes_dir.rglob("*.md"))[:5]:
            if file.is_symlink() or not file.resolve().is_relative_to(safe_notes):
                continue
            previews.append(
                {
                    "path": file.relative_to(notes_dir).as_posix(),
                    "preview": file.read_text("utf-8", errors="replace")[:800],
                }
            )
    safe_home = home.resolve()
    storage_bytes = sum(
        path.stat().st_size
        for path in home.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and path.resolve().is_relative_to(safe_home)
    )
    return {
        "notes": note_count,
        "storage_bytes": storage_bytes,
        "vectors": {
            "total": int(vectors_total),
            "ready": int(vectors_ready),
            "pending": int(vectors_total - vectors_ready),
        },
        "previews": previews,
    }


async def workspace_summary(home: Path) -> dict[str, object]:
    summary = await asyncio.to_thread(_summary, home)
    config_path = home / "config" / "config.json"
    if config_path.exists():
        import json

        config = json.loads(config_path.read_text("utf-8"))
        summary["database_backend"] = config.get("database_backend", "sqlite")
        database_url = config.get("database_url")
        if config.get("database_backend") == "postgres" and database_url:
            import asyncpg

            connection = await asyncpg.connect(
                database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
            )
            try:
                if await connection.fetchval("SELECT to_regclass('public.entity')"):
                    summary["notes"] = await connection.fetchval(
                        "SELECT count(*) FROM entity WHERE content_type='text/markdown'"
                    )
                if await connection.fetchval(
                    "SELECT to_regclass('public.search_vector_chunks')"
                ):
                    total, ready = await connection.fetchrow(
                        "SELECT count(*), coalesce(count(*) FILTER (WHERE embedding_status='ready'), 0) FROM search_vector_chunks"
                    )
                    summary["vectors"] = {
                        "total": total,
                        "ready": ready,
                        "pending": total - ready,
                    }
                database_bytes = await connection.fetchval(
                    "SELECT pg_database_size(current_database())"
                )
                summary["storage_bytes"] = (
                    int(summary["storage_bytes"]) + database_bytes
                )
            finally:
                await connection.close()
    return summary


def _graph(home: Path) -> dict[str, list[dict[str, object]]]:
    """Build a workspace-local graph from Markdown files and Obsidian wikilinks."""
    notes_dir = home / "notes"
    if not notes_dir.is_dir():
        return {"nodes": [], "edges": []}
    safe_root = notes_dir.resolve()
    files = [
        path for path in notes_dir.rglob("*.md")
        if not path.is_symlink() and path.resolve().is_relative_to(safe_root)
    ]
    by_title = {path.stem.casefold(): path for path in files}
    by_path = {path.relative_to(notes_dir).with_suffix("").as_posix().casefold(): path for path in files}
    nodes = []
    edges = set()
    for path in files:
        relative = path.relative_to(notes_dir).as_posix()
        source = relative[:-3]
        content = path.read_text("utf-8", errors="replace")
        nodes.append({"id": relative, "title": path.stem, "path": relative, "links": 0})
        for target in WIKILINK.findall(content):
            destination = by_path.get(target.strip().casefold()) or by_title.get(target.strip().casefold())
            if destination:
                edges.add((relative, destination.relative_to(notes_dir).as_posix()))
    counts = {node["id"]: 0 for node in nodes}
    for source, target in edges:
        counts[source] += 1
        counts[target] += 1
    for node in nodes:
        node["links"] = counts[node["id"]]
    return {"nodes": nodes, "edges": [{"source": s, "target": t} for s, t in sorted(edges)]}


async def workspace_graph(home: Path) -> dict[str, list[dict[str, object]]]:
    return await asyncio.to_thread(_graph, home)
