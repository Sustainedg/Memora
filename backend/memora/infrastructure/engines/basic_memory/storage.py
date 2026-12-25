"""Bridge between engine scopes and explicit project storage objects."""

from __future__ import annotations

from pathlib import Path

from memora.domain.engine import EngineDeploymentMode, EngineScope
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
)


def _default_data_root() -> Path:
    from memora.settings import DATA_ROOT

    return DATA_ROOT


def storage_for_scope(
    scope: EngineScope, data_root: Path | None = None
) -> UserStorage | SharedEngineStorage:
    """Resolve the explicit storage object owned by one engine scope."""
    root = data_root if data_root is not None else _default_data_root()
    if scope.mode == EngineDeploymentMode.SHARED:
        return SharedEngineStorage.for_root(root)
    if not scope.owner_id or not scope.workspace_data_dir:
        raise ValueError("Engine scope is missing workspace storage")
    # Always validate the workspace directory against the deployment root;
    # never derive the root from the untrusted path being validated.
    return UserStorage.for_workspace(root, scope.owner_id, scope.workspace_data_dir)


def scope_for_storage(
    storage: UserStorage | SharedEngineStorage, *, scope_id: str | None = None
) -> EngineScope:
    """Build the scope identifying an explicit storage object."""
    if isinstance(storage, SharedEngineStorage):
        return EngineScope(scope_id="shared-engine", mode=EngineDeploymentMode.SHARED)
    return EngineScope(
        scope_id=scope_id or storage.owner_id,
        mode=EngineDeploymentMode.ISOLATED,
        owner_id=storage.owner_id,
        workspace_data_dir=str(storage.home),
    )
