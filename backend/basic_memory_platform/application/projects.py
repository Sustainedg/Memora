"""Workspace-scoped Project lifecycle use cases."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basic_memory_platform.domain.projects import validate_project_name
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import (
    Agent,
    AuditEvent,
    Project,
    ProjectAgentGrant,
    Workspace,
)
from basic_memory_platform.infrastructure.project_storage import project_directory
from basic_memory_platform.infrastructure.runtime.layout import (
    SharedEngine,
    engine_home,
    shared_engine,
)
from basic_memory_platform.infrastructure.runtime.registry import sync_registry
from basic_memory_platform.manager import provision_workspace_database


class ProjectNotFound(Exception):
    """The requested project does not belong to the authenticated workspace."""


class ProjectStorageMissing(Exception):
    pass


class ProjectNameConflict(Exception):
    """The workspace already has a Project with this name."""


class AgentActive(Exception):
    pass


class DefaultProjectConflict(Exception):
    """The default project cannot be removed until another is selected."""


class ProjectPathViolation(Exception):
    """A persisted project path escapes its Workspace or uses a symlink."""


class ProjectRegistryUnavailable(Exception):
    """Basic Memory's project registry could not be synchronized."""


def search_ids(project_ids: list[str]) -> set[str]:
    try:
        ids = {str(UUID(value)) for value in project_ids}
    except ValueError as error:
        raise ProjectNotFound from error
    if not 1 <= len(ids) <= 32 or len(ids) != len(project_ids):
        raise ProjectNotFound
    return ids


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
        self._instance = asyncio.Lock()
        self._owner: asyncio.Task[object] | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def coordinate(self) -> AsyncIterator[None]:
        """Maintenance calls synchronize in the same task. Child tasks cannot inherit ownership."""
        task = asyncio.current_task()
        if not shared_engine() or task is self._owner:
            yield
            return
        async with self._instance:
            self._owner = task
            try:
                yield
            finally:
                self._owner = None

    def home(self, workspace: Workspace) -> Path:
        return engine_home(self._data_root, Path(workspace.data_dir))

    async def maintenance_workspaces(self) -> list[Workspace]:
        async with self._sessions() as session:
            return list(await session.scalars(select(Workspace).order_by(Workspace.id)))

    async def prepare_engine(self) -> None:
        """Rebuild the shared registry before serving requests, never merge user secrets."""
        marker = self._data_root / "shared-engine" / "active"
        was_shared = await asyncio.to_thread(marker.is_file)
        shared = shared_engine()
        if not shared and not was_shared:
            return
        workspaces = await self.maintenance_workspaces()
        if shared:
            home = marker.parent
            if not await workspace_configs.read(home):
                settings = await provision_workspace_database("shared")
                settings.pop("database_name", None)
                await workspace_configs.initialize(home, home / "notes", settings)
            entries = []
            for workspace in workspaces:
                records = await self._all_for_workspace(workspace)
                for item in records:
                    if item.state in {"active", "provisioning"}:
                        await self.project_root(workspace, item)
                        entries.append(item)
            await workspace_configs.sync_project_registry(
                home, entries, shared=True, reset=True
            )
        else:
            for workspace in workspaces:
                home = Path(workspace.data_dir)
                if "database_backend" not in await workspace_configs.read(home):
                    settings = await provision_workspace_database(workspace.owner_id)
                    settings.pop("database_name", None)
                    await workspace_configs.update(home, dict(settings))
        if shared != was_shared:
            async with self._sessions() as session:
                for workspace in workspaces:
                    await session.execute(
                        update(Project)
                        .where(Project.workspace_id == workspace.id)
                        .values(memory_project_id=None)
                    )
                    await session.execute(
                        update(Workspace)
                        .where(Workspace.id == workspace.id)
                        .values(sync_pending=True)
                    )
                await session.commit()
            if shared:
                await asyncio.to_thread(marker.touch)
            else:
                await asyncio.to_thread(marker.unlink)

    def lock(self, workspace: Workspace | SharedEngine) -> asyncio.Lock:
        return self.workspace_lock(workspace.id)

    def workspace_lock(self, workspace_id: str) -> asyncio.Lock:
        return self._locks.setdefault(workspace_id, asyncio.Lock())

    @staticmethod
    def _visible(workspace: Workspace):
        """Owner-only scope. Agent policy must be supplied separately."""
        return select(Project).where(
            Project.workspace_id == workspace.id,
            Project.state == "active",
            Project.visibility.in_(
                ("user_private", "agent_private", "workspace_shared")
            ),
        )

    async def owner_search_scope(
        self, workspace: Workspace, project_ids: list[str]
    ) -> list[Project]:
        ids = search_ids(project_ids)
        async with self._sessions() as session:
            projects = list(
                await session.scalars(
                    self._visible(workspace).where(Project.id.in_(ids))
                )
            )
            if len(projects) != len(ids):
                raise ProjectNotFound
            return projects

    async def list_active(self, workspace: Workspace) -> list[Project]:
        async with self._sessions() as session:
            return list(
                await session.scalars(
                    self._visible(workspace).order_by(Project.created_at, Project.id)
                )
            )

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
        query = self._visible(workspace)
        if project_id is None:
            query = query.where(Project.is_default.is_(True))
        else:
            try:
                query = query.where(Project.id == str(UUID(project_id)))
            except (ValueError, TypeError) as error:
                raise ProjectNotFound from error
        async with self._sessions() as session:
            project = await session.scalar(query)
        if project is None:
            raise ProjectNotFound
        return project

    async def _commit(self, session: AsyncSession, workspace: Workspace) -> None:
        await session.execute(
            update(Workspace)
            .where(Workspace.id == workspace.id)
            .values(sync_pending=True)
        )
        await session.commit()

    async def create(
        self,
        workspace: Workspace,
        raw_name: str,
        request_id: str | None = None,
        *,
        shared: bool = False,
        agent_request: str | None = None,
    ) -> Project:
        async with self.coordinate(), self.lock(workspace):
            name = validate_project_name(raw_name)
            existing = await self._all_for_workspace(workspace)
            agent = None
            if agent_request:
                async with self._sessions() as session:
                    previous = await session.scalar(
                        select(Agent).where(
                            Agent.workspace_id == workspace.id,
                            Agent.request_id == agent_request,
                        )
                    )
                if previous:
                    for item in existing:
                        if item.owner_agent_id == previous.id and previous.name == name:
                            return item
                    raise ProjectNameConflict
                agent = Agent(
                    id=str(uuid4()),
                    workspace_id=workspace.id,
                    name=name,
                    status="active",
                    request_id=agent_request,
                )
                name = f"Agent · {name}"
            elif request_id:
                for item in existing:
                    if item.request_id == request_id:
                        if (
                            shared != (item.visibility == "workspace_shared")
                            or item.name != name
                            or item.state != "active"
                        ):
                            raise ProjectNameConflict
                        return item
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
                owner_agent_id=agent.id if agent else None,
                is_default=agent is None
                and not any(item.state == "active" for item in existing),
                visibility="agent_private"
                if agent
                else "workspace_shared"
                if shared
                else "user_private",
                state="active",
                request_id=request_id,
            )
            try:
                async with self._sessions() as session:
                    if agent:
                        session.add(agent)
                        await session.flush()
                        session.add(
                            AuditEvent(
                                workspace_id=workspace.id,
                                actor_id=workspace.owner_id,
                                actor_type="user",
                                project_id=project.id,
                                action="agent.create",
                                result="success",
                            )
                        )
                    if shared:
                        session.add(
                            AuditEvent(
                                workspace_id=workspace.id,
                                actor_id=workspace.owner_id,
                                actor_type="user",
                                project_id=project.id,
                                action="share",
                                result="success",
                            )
                        )
                    session.add(project)
                    await self._commit(session, workspace)
            except (SQLAlchemyError, asyncio.CancelledError) as error:
                # Only discard an empty directory after a confirmed rollback.
                async with self._sessions() as check:
                    if not await check.scalar(
                        select(Project.id).where(
                            Project.workspace_id == workspace.id,
                            Project.id == project.id,
                        )
                    ):
                        await asyncio.to_thread(root.rmdir)
                if isinstance(error, IntegrityError):
                    raise ProjectNameConflict from error
                raise
            await self._publish(workspace)
            return await self.get_active(workspace, project_id)

    async def set_default(self, workspace: Workspace, project_id: str) -> Project:
        async with self.coordinate(), self.lock(workspace):
            project = await self.get_active(workspace, project_id)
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
                await self._commit(session, workspace)
            await self._publish(workspace)
            return await self.get_active(workspace, project.id)

    async def delete(self, workspace: Workspace, project_id: str) -> None:
        async with self.coordinate(), self.lock(workspace):
            project = await self.get_active(workspace, project_id)
            if project.owner_agent_id:
                async with self._sessions() as session:
                    status = await session.scalar(
                        select(Agent.status).where(
                            Agent.workspace_id == workspace.id,
                            Agent.id == project.owner_agent_id,
                        )
                    )
                if status != "disabled":
                    raise AgentActive
            if project.is_default:
                raise DefaultProjectConflict
            async with self._sessions() as session:
                if project.visibility == "workspace_shared":
                    await session.execute(
                        update(ProjectAgentGrant)
                        .where(
                            ProjectAgentGrant.workspace_id == workspace.id,
                            ProjectAgentGrant.project_id == project.id,
                            ProjectAgentGrant.revoked_at.is_(None),
                        )
                        .values(revoked_at=func.now())
                    )
                    session.add(
                        AuditEvent(
                            workspace_id=workspace.id,
                            actor_id=workspace.owner_id,
                            actor_type="user",
                            project_id=project.id,
                            action="unshare",
                            result="success",
                        )
                    )
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == project.id,
                        Project.workspace_id == workspace.id,
                        Project.state == "active",
                    )
                    .values(
                        permission_version=Project.permission_version + 1,
                        state="deleted",
                        memory_project_id=None,
                    )
                )
                await self._commit(session, workspace)
            await self._publish(workspace)

    async def restore(self, workspace: Workspace, project_id: str) -> Project:
        async with self.coordinate(), self.lock(workspace):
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
                if not await asyncio.to_thread(root.is_dir):
                    raise ProjectStorageMissing
                if os.name != "nt":
                    await asyncio.to_thread(root.chmod, 0o700)
                await session.execute(
                    Project.__table__.update()
                    .where(
                        Project.id == normalized_id,
                        Project.workspace_id == workspace.id,
                        Project.state == "deleted",
                    )
                    .values(state="active", memory_project_id=None)
                )
                await self._commit(session, workspace)
            await self._publish(workspace)
            return await self.get_active(workspace, normalized_id)

    async def runtime_url(self, workspace: Workspace) -> str:
        if not self._runtime_ensure:
            raise ProjectRegistryUnavailable
        runtime = await self._runtime_ensure(self.home(workspace), self._data_root)
        url = runtime.get("url")
        if not runtime.get("running") or not isinstance(url, str):
            raise ProjectRegistryUnavailable
        return url

    async def resolve_memory_id(
        self, workspace: Workspace, project: Project
    ) -> str | None:
        from basic_memory_platform.workspace import resolve_basic_memory_project_id

        root = await self.project_root(workspace, project)
        return await resolve_basic_memory_project_id(self.home(workspace), root)

    async def project_root(self, workspace: Workspace, project: Project) -> Path:
        return await asyncio.to_thread(self._validate_project_root, workspace, project)

    @staticmethod
    def _validate_project_root(workspace: Workspace, project: Project) -> Path:
        workspace_root = Path(workspace.data_dir).resolve()
        raw_root = Path(project.root_path).absolute()
        if raw_root.is_symlink() or raw_root.is_junction():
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
            if parent.is_symlink() or parent.is_junction() or parent == parent.parent:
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

    async def _publish(self, workspace: Workspace) -> bool:
        """Local changes are committed. A failed publication stays retryable."""
        try:
            records = await self._all_for_workspace(workspace)
            for item in records:
                if item.state in {"active", "provisioning"}:
                    await self.project_root(workspace, item)
            await workspace_configs.sync_project_registry(
                self.home(workspace), records, shared=shared_engine()
            )
        except (OSError, ValueError, ProjectPathViolation):
            return False
        return True

    async def synchronize(self, workspace: Workspace) -> bool:
        async with self.coordinate(), self.lock(workspace):
            if not await self._publish(workspace):
                raise ProjectRegistryUnavailable
            home = self.home(workspace)
            if not self._runtime_ensure:
                return False
            runtime = await self._runtime_ensure(home, self._data_root)
            if not runtime.get("running"):
                return False
            try:
                await sync_registry(runtime.get("url"))
                records = await self._all_for_workspace(workspace)
                ids = {}
                for item in records:
                    if item.state in {"active", "provisioning"}:
                        external = await self.resolve_memory_id(workspace, item)
                        if not external or external in ids.values():
                            raise ProjectRegistryUnavailable
                        ids[item.id] = external
            except (OSError, ValueError) as error:
                raise ProjectRegistryUnavailable from error
            async with self._sessions() as session:
                await session.execute(
                    update(Project)
                    .where(Project.workspace_id == workspace.id)
                    .values(memory_project_id=None)
                )
                for item in records:
                    values = (
                        {"state": "active", "memory_project_id": ids[item.id]}
                        if item.id in ids
                        else {"state": "deleted", "is_default": False}
                    )
                    await session.execute(
                        update(Project)
                        .where(
                            Project.workspace_id == workspace.id, Project.id == item.id
                        )
                        .values(**values)
                    )
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == workspace.id)
                    .values(sync_pending=False)
                )
                await session.commit()
            return True

    async def sync_active(self) -> None:
        """Retry durable registry changes only for already started workspaces."""
        from basic_memory_platform.manager import runtime_active

        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            if (
                runtime_active(self.home(workspace))
                and not self.lock(workspace).locked()
            ):
                try:
                    await self.synchronize(workspace)
                except (ProjectRegistryUnavailable, OSError, SQLAlchemyError):
                    # The durable flag remains set for the next pass.
                    continue

    async def recover(self) -> None:
        """Recover interrupted legacy transitions without starting idle runtimes."""
        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            async with self.coordinate(), self.lock(workspace):
                if await self._publish(workspace):
                    async with self._sessions() as session:
                        for before, after in [
                            ("provisioning", "active"),
                            ("deleting", "deleted"),
                        ]:
                            await session.execute(
                                update(Project)
                                .where(
                                    Project.workspace_id == workspace.id,
                                    Project.state == before,
                                )
                                .values(state=after)
                            )
                        await session.commit()
