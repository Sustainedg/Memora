"""Compatibility exports for Project-scoped workspace views."""

from memora.infrastructure.notes.views import (
    resolve_basic_memory_project_id,
    workspace_graph,
    workspace_summary,
)

__all__ = [
    "resolve_basic_memory_project_id",
    "workspace_graph",
    "workspace_summary",
]
