"""Initial workspace and private project for a newly inserted user."""

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from basic_memory_platform.infrastructure.config import WorkspaceConfigStore
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace


async def create_workspace(
    session: AsyncSession,
    root: Path,
    user: User,
    store: WorkspaceConfigStore,
    database_settings: dict[str, str],
) -> None:
    home = root / "users" / user.id
    notes_root = await asyncio.to_thread((home / "notes").resolve)
    await store.initialize(home, notes_root, database_settings)

    workspace = Workspace(owner_id=user.id, data_dir=str(home))
    session.add(workspace)
    await session.flush()
    session.add(
        Project(
            workspace_id=workspace.id,
            name="Personal",
            memory_project_name="main",
            root_path=str(notes_root),
            is_default=True,
            visibility="user_private",
            state="active",
        )
    )
