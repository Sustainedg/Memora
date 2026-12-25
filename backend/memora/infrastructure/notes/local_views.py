"""Pure local Markdown views that never depend on an engine process."""

from __future__ import annotations

import asyncio
import heapq
import re
from pathlib import Path

from memora.infrastructure.notes.filesystem import (
    NoteNotFound,
    NotePathInvalid,
    markdown_files,
)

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


def local_project_summary(
    project_root: Path | None,
    *,
    include_previews: bool = True,
    scan_notes: bool = True,
) -> dict[str, object]:
    """Scan only this authorized local Project root; never touch the engine DB."""
    note_files = safe_markdown_files(project_root) if project_root else []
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
        "previews": previews,
    }


async def local_summary_async(
    project_root: Path | None,
    *,
    include_previews: bool = True,
    scan_notes: bool = True,
) -> dict[str, object]:
    root = (
        await asyncio.to_thread(project_root.resolve)
        if scan_notes and project_root is not None
        else None
    )
    return await asyncio.to_thread(
        local_project_summary,
        root,
        include_previews=include_previews,
        scan_notes=scan_notes,
    )


def note_previews(
    project_root: Path, query: str = "", paths: list[str] | None = None
) -> list[dict[str, str]]:
    """Read local previews for authorized note paths without engine access."""
    if paths is None:
        paths = [
            path.relative_to(project_root).as_posix()
            for path in safe_markdown_files(project_root)
        ]
    matches: list[dict[str, str]] = []
    term = query.casefold()
    for path in dict.fromkeys(paths):
        try:
            note = markdown_files.read_snapshot(project_root, path)
        except (NoteNotFound, NotePathInvalid, FileNotFoundError):
            continue
        if term in path.casefold() or term in note.content.casefold():
            matches.append(
                {
                    "path": note.path,
                    "preview": note.content[:240],
                    "sha256": note.sha256,
                }
            )
    return matches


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
