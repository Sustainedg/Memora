"""Workspace-scoped Project lifecycle use cases."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basic_memory_platform.domain.projects import validate_project_name
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import Project, Workspace
from basic_memory_platform.infrastructure.project_storage import project_directory


class ProjectNotFound(Exception):
    """The requested project does not belong to the authenticated workspace."""


class ProjectNameConflict(Exception):
    """The workspace already has a Project with this name."""


class DefaultProjectConflict(Exception):
    """The default project cannot be removed until another is selected."""


class ProjectPathViolation(Exception):
    """A persisted project path escapes its Workspace or uses a symlink."""


class ProjectRegistryUnavailable(Exception):
    """Basic Memory's project registry could not be synchronized."""


class ProjectService:
    """Coordinate platform Project records and Basic Memory's per-Workspace map."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        data_root: Path,
        runtime_ensure: Callable[[Path, Path], Awaitable[dict[str, object]]]
        | None = None,
    ) -> None:
        self._sessions = session_factory
        self._data_root = data_root
        self._runtime_ensure = runtime_ensure
        self._lifecycle_lock = asyncio.Lock()

    async def list_active(self, workspace: Workspace) -> list[Project]:
        async with self._lifecycle_lock:
            return await self._reconcile_unlocked(workspace)

    async def list_archived(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                (
                    await session.scalars(
                        select(Project)
                        .where(
                            Project.workspace_id == workspace.id,
                            Project.state == "deleted",
                        )
                        .order_by(Project.created_at, Project.id)
                    )
                ).all()
            )

    async def get_active(self, workspace: Workspace, project_id: str | None) -> Project:
        async with self._lifecycle_lock:
            return await self._get_active_unlocked(workspace, project_id)

    async def _get_active_unlocked(
        self, workspace: Workspace, project_id: str | None
    ) -> Project:
        active = await self._reconcile_unlocked(workspace)
        if project_id is None:
            project = next((item for item in active if item.is_default), None)
        else:
            try:
                normalized_id = str(UUID(project_id))
            except (ValueError, TypeError) as error:
                raise ProjectNotFound from error
            project = next((item for item in active if item.id == normalized_id), None)
        if project is None:
            raise ProjectNotFound
        await self.project_root(workspace, project)
        return project

    async def create(self, workspace: Workspace, raw_name: str) -> Project:
        async with self._lifecycle_lock:
            name = validate_project_name(raw_name)
            existing = await self._all_for_workspace(workspace)
            if any(item.name.casefold() == name.casefold() for item in existing):
                raise ProjectNameConflict

            project_id = str(uuid4())
            try:
                root = await asyncio.to_thread(
                    project_directory, Path(workspace.data_dir), project_id
                )
            except ValueError as error:
                raise ProjectPathViolation from error
            await asyncio.to_thread(root.mkdir, parents=True, exist_ok=False)
            if root != await asyncio.to_thread(root.resolve):
                raise ProjectPathViolation
            if os.name != "nt":
                await asyncio.to_thread(root.chmod, 0o700)
            project = Project(
                id=project_id,
                workspace_id=workspace.id,
                name=name,
                memory_project_name=f"p_{project_id}",
                root_path=str(root),
                is_default=not any(item.state == "active" for item in existing),
                visibility="user_private",
                state="provisioning",
            )
            try:
                async with self._sessions() as session:
                    session.add(project)
                    await session.commit()
            except IntegrityError as error:
                await asyncio.to_thread(root.rmdir)
                raise ProjectNameConflict from error
            active = await self._reconcile_unlocked(workspace)
            created = next((item for item in active if item.id == project_id), None)
            if created is None:
                raise ProjectRegistryUnavailable
            return created

    async def set_default(self, workspace: Workspace, project_id: str) -> Project:
        async with self._lifecycle_lock:
            project = await self._get_active_unlocked(workspace, project_id)
            async with self._sessions() as session:
                await session.execute(
                    Project.__table__.update()
                    .where(Project.workspace_id == workspace.id)
                    .values(is_default=False)
                )
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(is_default=True)
                )
                await session.commit()
            active = await self._reconcile_unlocked(workspace)
            return next(item for item in active if item.id == project.id)

    async def delete(self, workspace: Workspace, project_id: str) -> None:
        async with self._lifecycle_lock:
            project = await self._get_active_unlocked(workspace, project_id)
            if project.is_default:
                raise DefaultProjectConflict
            async with self._sessions() as session:
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(state="deleting")
                )
                await session.commit()
            await self._reconcile_unlocked(workspace)

    async def restore(self, workspace: Workspace, project_id: str) -> Project:
        async with self._lifecycle_lock:
            try:
                normalized_id = str(UUID(project_id))
            except (ValueError, TypeError) as error:
                raise ProjectNotFound from error
            async with self._sessions() as session:
                project = await session.scalar(
                    select(Project).where(
                        Project.id == normalized_id,
                        Project.workspace_id == workspace.id,
                        Project.state == "deleted",
                    )
                )
                if project is None:
                    raise ProjectNotFound
                root = await self.project_root(workspace, project)
                await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
                if os.name != "nt":
                    await asyncio.to_thread(root.chmod, 0o700)
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == normalized_id,
                        Project.workspace_id == workspace.id,
                        Project.state == "deleted",
                    )
                    .values(state="provisioning", memory_project_id=None)
                )
                await session.commit()
            active = await self._reconcile_unlocked(workspace)
            restored = next((item for item in active if item.id == normalized_id), None)
            if restored is None:
                raise ProjectRegistryUnavailable
            return restored

    async def resolve_memory_id(
        self, workspace: Workspace, project: Project
    ) -> str | None:
        from basic_memory_platform.workspace import resolve_basic_memory_project_id

        root = await self.project_root(workspace, project)
        return await resolve_basic_memory_project_id(
            Path(workspace.data_dir), root
        )

    async def persist_memory_id(
        self, workspace: Workspace, project: Project, memory_project_id: str
    ) -> None:
        async with self._lifecycle_lock:
            async with self._sessions() as session:
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(memory_project_id=memory_project_id)
                )
                await session.commit()

    async def project_root(self, workspace: Workspace, project: Project) -> Path:
        return await asyncio.to_thread(self._validate_project_root, workspace, project)

    @staticmethod
    def _validate_project_root(workspace: Workspace, project: Project) -> Path:
        workspace_root = Path(workspace.data_dir).resolve()
        raw_root = Path(project.root_path).absolute()
        if raw_root.is_symlink():
            raise ProjectPathViolation
        root = raw_root.resolve()
        if root == workspace_root or not root.is_relative_to(workspace_root):
            raise ProjectPathViolation
        legacy_root = (workspace_root / "notes").resolve()
        managed_root = workspace_root / "projects"
        expected_project_root = (managed_root / project.id).resolve()
        is_legacy_default = (
            root == legacy_root and project.memory_project_name == "main"
        )
        if root != expected_project_root and not is_legacy_default:
            raise ProjectPathViolation
        parent = raw_root.parent
        while parent != workspace_root:
            if parent.is_symlink() or parent == parent.parent:
                raise ProjectPathViolation
            parent = parent.parent
        return root

    async def _all_for_workspace(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                (
                    await session.scalars(
                        select(Project)
                        .where(Project.workspace_id == workspace.id)
                        .order_by(Project.created_at, Project.id)
                    )
                ).all()
            )

    async def _reconcile_unlocked(self, workspace: Workspace) -> list[Project]:
        home = await asyncio.to_thread((Path(workspace.data_dir)).resolve)
        records = await self._all_for_workspace(workspace)
        records = [project for project in records if project.state != "deleted"]
        for project in records:
            if project.state != "deleting":
                await self.project_root(workspace, project)
        try:
            await workspace_configs.sync_project_registry(home, records)
        except (OSError, ValueError) as error:
            raise ProjectRegistryUnavailable from error

        pending = [
            item for item in records if item.state in {"provisioning", "deleting"}
        ]
        if pending and self._runtime_ensure:
            runtime = await self._runtime_ensure(home, self._data_root)
            if runtime.get("running"):
                runtime_url = runtime.get("url")
                if not isinstance(runtime_url, str):
                    raise ProjectRegistryUnavailable
                try:
                    async with httpx.AsyncClient(timeout=30) as client:
                        response = await client.post(
                            f"{runtime_url}/v2/projects/config/sync"
                        )
                        response.raise_for_status()
                except httpx.HTTPError as error:
                    raise ProjectRegistryUnavailable from error

        async with self._sessions() as session:
            for project in pending:
                target_state = (
                    "active" if project.state == "provisioning" else "deleted"
                )
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == project.state,
                    )
                    .values(state=target_state)
                )
            await session.commit()
            return list(
                (
                    await session.scalars(
                        select(Project)
                        .where(
                            Project.workspace_id == workspace.id,
                            Project.state == "active",
                        )
                        .order_by(Project.created_at, Project.id)
                    )
                ).all()
            )
