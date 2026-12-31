"""Focused internal service collaborators backing the ProjectService facade."""

from __future__ import annotations

import os
from pathlib import Path

UNRESOLVED_RENAME_STAGES: tuple[str, ...] = (
    "prepared",
    "directory_moved",
    "committed",
    "blocked",
)

RECOVERABLE_RENAME_STAGES: tuple[str, ...] = (
    "prepared",
    "directory_moved",
    "committed",
)


def registry_key(raw: str) -> str:
    """Normalize one engine path so registrations can be compared exactly."""
    return os.path.normcase(str(Path(raw).resolve()))
