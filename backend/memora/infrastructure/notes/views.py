"""Compatibility read-only views over isolated Basic Memory data.

The local file views live in ``local_views`` and engine table access lives in
``infrastructure.engines.basic_memory.db_inspector``. This module stays as a
thin transition facade for existing callers and tests.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Protocol

from memora.domain.engine import VectorStats
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.engines.basic_memory import db_inspector
from memora.infrastructure.notes.local_views import (
    WIKILINK,
    _graph,
    project_activity,
    safe_markdown_files,
    workspace_graph,
)

__all__ = [
    "WIKILINK",
    "ViewStorage",
    "_graph",
    "known_vector_counts",
    "project_activity",
    "read_project_registry",
    "registry_key",
    "resolve_basic_memory_project_id",
    "resolve_project_bindings",
    "safe_markdown_files",
    "unknown_vector_counts",
    "workspace_graph",
    "workspace_summary",
]


def known_vector_counts(total: int, ready: int) -> dict[str, object]:
    """Report counted vector chunks."""
    return VectorStats.known(total, ready).to_dict()


def unknown_vector_counts() -> dict[str, object]:
    """Report that the statistics could not be read instead of faking zeros."""
    return VectorStats.unknown().to_dict()


def registry_key(raw: str) -> str:
    """Normalize one engine path so registrations can be compared exactly."""
    return os.path.normcase(str(Path(raw).resolve()))


class ViewStorage(Protocol):
    """Explicit storage paths for the engine that owns one Workspace's data."""

    config_file: Path
    database: Path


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
    from memora.infrastructure.notes.local_views import local_summary_async

    summary = await local_summary_async(
        root, include_previews=include_previews, scan_notes=scan_notes
    )
    config = await workspace_configs.read(storage)
    summary["vectors"] = (
        await db_inspector.vector_stats(storage, config, memory_project_id)
    ).to_dict()
    if config:
        summary["database_backend"] = config.get("database_backend", "sqlite")
    return summary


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


async def read_project_registry(
    storage: ViewStorage,
) -> list[tuple[int, str, str]] | None:
    """Read Basic Memory's project registry once, in a controlled read only way."""
    try:
        config = await workspace_configs.read(storage)
    except (OSError, ValueError):
        return None
    return await db_inspector.read_project_registry(storage, config)


async def resolve_project_bindings(
    storage: ViewStorage, roots: set[Path]
) -> dict[Path, tuple[str, int]]:
    """Read routing metadata once per request, never note content."""
    rows = await read_project_registry(storage)
    if rows is None:
        return {}
    return await asyncio.to_thread(_match_projects, rows, roots)
