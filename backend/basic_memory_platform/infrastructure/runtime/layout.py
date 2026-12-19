"""Deployment-wide engine selection. Never selected by a request."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


def shared_engine() -> bool:
    from basic_memory_platform.settings import CONFIG

    return CONFIG.shared


def engine_home(root: Path, workspace_home: Path) -> Path:
    return root / "shared-engine" if shared_engine() else workspace_home


def shared_name(project_id: str) -> str:
    return f"p_{UUID(project_id)}"


@dataclass(frozen=True)
class SharedEngine:
    data_dir: str
    id: str = "shared-engine"
