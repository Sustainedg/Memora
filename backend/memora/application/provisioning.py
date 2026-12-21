"""Initial workspace and private project for a newly inserted user."""

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from memora.domain.projects import INITIAL_PROJECT_NAME, directory_key
from memora.infrastructure.config import WorkspaceConfigStore
from memora.infrastructure.db.models import Project, User, Workspace
from memora.infrastructure.project_storage import (
    UserStorage,
    ensure_initial_project_directory,
)

__all__ = ["INITIAL_PROJECT_NAME", "add_workspace_rows", "create_workspace"]


def workspace_paths(root: Path, owner_id: str) -> tuple[UserStorage, Path]:
    """Resolve the paths of a new workspace without touching the disk."""
    storage = UserStorage.for_owner(root, owner_id)
    return storage, storage.project_root(INITIAL_PROJECT_NAME)


async def add_workspace_rows(
    session: AsyncSession, root: Path, user: User
) -> tuple[UserStorage, Path]:
    """Add the workspace and its first project without touching the disk."""
    storage, project_root = workspace_paths(root, user.id)
    workspace = Workspace(owner_id=user.id, data_dir=str(storage.home))
    session.add(workspace)
    await session.flush()
    session.add(
        Project(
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
    )
    return storage, project_root


async def publish_workspace_files(
    store: WorkspaceConfigStore,
    storage: UserStorage,
    project_root: Path,
    database_settings: dict[str, str],
) -> None:
    """Create the directory and the Basic Memory config of one workspace."""
    await asyncio.to_thread(
        ensure_initial_project_directory, storage, INITIAL_PROJECT_NAME
    )
    await store.initialize(storage, project_root, database_settings)


async def create_workspace(
    session: AsyncSession,
    root: Path,
    user: User,
    store: WorkspaceConfigStore,
    database_settings: dict[str, str],
) -> None:
    storage, project_root = await add_workspace_rows(session, root, user)
    await publish_workspace_files(store, storage, project_root, database_settings)
