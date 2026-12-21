"""Deployment-wide engine selection and explicit storage resolution."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from memora.infrastructure.project_storage import SharedEngineStorage, UserStorage


def shared_engine() -> bool:
    from memora.settings import CONFIG

    return CONFIG.shared


def shared_name(project_id: str) -> str:
    return f"p_{UUID(project_id)}"


@dataclass(frozen=True)
class SharedEngine:
    data_dir: str
    id: str = "shared-engine"


def shared_scope(data_root: str | Path) -> SharedEngine:
    """The deployment-wide index scope, resolved from the explicit shared storage."""
    return SharedEngine(str(SharedEngineStorage.for_root(data_root).root))


def shared_engine_root(data_root: str | Path) -> Path:
    """The controlled shared engine directory; never a project or user path."""
    return SharedEngineStorage.for_root(data_root).root


def user_storage(data_root: str | Path, workspace: object) -> UserStorage:
    """Storage owned by the user behind one Workspace."""
    return UserStorage.for_workspace(data_root, workspace.owner_id, workspace.data_dir)


def workspace_storage(
    data_root: str | Path, workspace: object
) -> UserStorage | SharedEngineStorage:
    """Storage that owns the engine serving one Workspace in the current mode."""
    if shared_engine():
        return SharedEngineStorage.for_root(data_root)
    return user_storage(data_root, workspace)


def scope_storage(
    data_root: str | Path, scope: object
) -> UserStorage | SharedEngineStorage:
    """Storage for an index scope: one Workspace or the deployment-wide engine."""
    if isinstance(scope, SharedEngine):
        return SharedEngineStorage.for_root(data_root)
    return workspace_storage(data_root, scope)
