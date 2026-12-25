"""Initial workspace and private project for a newly inserted user."""

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from memora.domain.engine import EngineDeploymentMode, EngineScope
from memora.domain.projects import INITIAL_PROJECT_NAME, directory_key
from memora.infrastructure.db.models import (
    Project,
    ProjectOwnershipEvidence,
    User,
    Workspace,
)
from memora.infrastructure.project_storage import (
    UserStorage,
    directory_manifest,
    ensure_initial_project_directory,
)

__all__ = ["INITIAL_PROJECT_NAME", "add_workspace_rows", "create_workspace"]


def workspace_paths(root: Path, owner_id: str) -> tuple[UserStorage, Path]:
    """Resolve the paths of a new workspace without touching the disk."""
    storage = UserStorage.for_owner(root, owner_id)
    return storage, storage.project_root(INITIAL_PROJECT_NAME)


async def add_workspace_rows(
    session: AsyncSession, root: Path, user: User
) -> tuple[UserStorage, Path, Project]:
    """Add the workspace and its first project without touching the disk."""
    storage, project_root = workspace_paths(root, user.id)
    workspace = Workspace(owner_id=user.id, data_dir=str(storage.home))
    session.add(workspace)
    await session.flush()
    project = Project(
        workspace_id=workspace.id,
        name=INITIAL_PROJECT_NAME,
        memory_project_name="main",
        root_path=str(project_root),
        directory_name=INITIAL_PROJECT_NAME,
        directory_key=directory_key(INITIAL_PROJECT_NAME),
        is_default=True,
        visibility="user_private",
        state="active",
    )
    session.add(project)
    await session.flush()
    return storage, project_root, project


async def add_initial_ownership_evidence(
    session: AsyncSession,
    workspace_id: str,
    project_id: str,
    directory_name: str,
    project_root: Path,
) -> None:
    """Record the initial directory proof inside the provisioning transaction."""
    manifest = await asyncio.to_thread(directory_manifest, project_root)
    session.add(
        ProjectOwnershipEvidence(
            workspace_id=workspace_id,
            project_id=project_id,
            directory_name=directory_name,
            manifest=manifest,
        )
    )


async def publish_workspace_files(
    engine: object,
    storage: UserStorage,
    project_root: Path,
    database_settings: dict[str, str],
    *,
    workspace_id: str | None = None,
) -> None:
    """Create the directory and the Basic Memory config of one workspace."""
    await asyncio.to_thread(
        ensure_initial_project_directory, storage, INITIAL_PROJECT_NAME
    )
    scope = EngineScope(
        scope_id=str(workspace_id or storage.owner_id),
        mode=EngineDeploymentMode.ISOLATED,
        owner_id=storage.owner_id,
        workspace_data_dir=str(storage.home),
    )
    await engine.registry.initialize_scope(  # type: ignore[attr-defined]
        scope, project_root, database_settings
    )


async def create_workspace(
    session: AsyncSession,
    root: Path,
    user: User,
    engine: object,
    database_settings: dict[str, str],
) -> None:
    storage, project_root, project = await add_workspace_rows(session, root, user)
    await publish_workspace_files(
        engine,
        storage,
        project_root,
        database_settings,
        workspace_id=project.workspace_id,
    )
    await add_initial_ownership_evidence(
        session,
        project.workspace_id,
        project.id,
        project.directory_name or "",
        project_root,
    )
