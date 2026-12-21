"""Workspace-scoped Project lifecycle use cases."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.domain.projects import (
    agent_project_name,
    directory_key,
    validate_project_name,
)
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.db.models import (
    Agent,
    AuditEvent,
    Project,
    ProjectAgentGrant,
    Workspace,
)
from memora.infrastructure.notes.views import read_project_registry, registry_key
from memora.infrastructure.project_storage import (
    ProjectDirectoryMissing,
    SharedEngineStorage,
    StorageConflict,
    StoragePathViolation,
    UserStorage,
    create_project_directory,
    resolve_project_root,
    unmanaged_project_directories,
)
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    user_storage,
    workspace_storage,
)
from memora.infrastructure.runtime.registry import sync_registry
from memora.manager import provision_workspace_database

logger = logging.getLogger(__name__)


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
        runtime_ensure: Callable[[object, Path], Awaitable[dict[str, object]]]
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

    def storage(self, workspace: Workspace) -> UserStorage | SharedEngineStorage:
        """The storage that owns the engine serving this Workspace right now."""
        return workspace_storage(self._data_root, workspace)

    def user_storage(self, workspace: Workspace) -> UserStorage:
        """This Workspace's own user storage, independent of the engine mode."""
        return user_storage(self._data_root, workspace)

    async def maintenance_workspaces(self) -> list[Workspace]:
        async with self._sessions() as session:
            return list(await session.scalars(select(Workspace).order_by(Workspace.id)))

    async def prepare_engine(self) -> None:
        """Republish the authorized registry before any engine process starts."""
        marker = SharedEngineStorage.for_root(self._data_root).active_marker
        was_shared = await asyncio.to_thread(marker.is_file)
        shared = shared_engine()
        workspaces = await self.maintenance_workspaces()
        if shared:
            storage = SharedEngineStorage.for_root(self._data_root)
            if not await workspace_configs.read(storage):
                settings = await provision_workspace_database("shared")
                settings.pop("database_name", None)
                await workspace_configs.initialize(storage, storage.main_root, settings)
        else:
            for workspace in workspaces:
                storage = self.user_storage(workspace)
                if "database_backend" not in await workspace_configs.read(storage):
                    settings = await provision_workspace_database(workspace.owner_id)
                    settings.pop("database_name", None)
                    await workspace_configs.update(storage, dict(settings))
        if shared:
            await self._publish_all(workspaces, shared=True, reset=True)
        else:
            # Independent mode publishes one workspace at a time: each user's
            # configuration must only ever contain that user's own projects,
            # including during a mode switch back from the shared engine.
            for workspace in workspaces:
                await self._publish(workspace)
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
            # Validate the caller's raw text before adding any fixed prefix.
            validate_project_name(raw_name)
            existing = await self._all_for_workspace(workspace)
            agent = None
            if agent_request:
                name = agent_project_name(raw_name)
                async with self._sessions() as session:
                    previous = await session.scalar(
                        select(Agent).where(
                            Agent.workspace_id == workspace.id,
                            Agent.request_id == agent_request,
                        )
                    )
                if previous:
                    for item in existing:
                        if item.owner_agent_id == previous.id and item.name == name:
                            return item
                    raise ProjectNameConflict
                agent = Agent(
                    id=str(uuid4()),
                    workspace_id=workspace.id,
                    # The Agent keeps its own display name; only the Project
                    # carries the fixed prefix.
                    name=validate_project_name(raw_name),
                    status="active",
                    request_id=agent_request,
                )
            else:
                name = validate_project_name(raw_name)
                if request_id:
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
            storage = self.user_storage(workspace)
            try:
                root = await asyncio.to_thread(create_project_directory, storage, name)
            except StorageConflict as error:
                raise ProjectNameConflict from error
            except StoragePathViolation as error:
                raise ProjectPathViolation from error
            project = Project(
                id=project_id,
                workspace_id=workspace.id,
                name=name,
                memory_project_name=f"p_{project_id}",
                root_path=str(root),
                directory_name=name,
                directory_key=directory_key(name),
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
        runtime = await self._runtime_ensure(self.storage(workspace), self._data_root)
        url = runtime.get("url")
        if not runtime.get("running") or not isinstance(url, str):
            raise ProjectRegistryUnavailable
        return url

    async def resolve_memory_id(
        self, workspace: Workspace, project: Project
    ) -> str | None:
        from memora.infrastructure.notes.views import resolve_basic_memory_project_id

        root = await self.project_root(workspace, project)
        return await resolve_basic_memory_project_id(self.storage(workspace), root)

    async def project_root(self, workspace: Workspace, project: Project) -> Path:
        return await asyncio.to_thread(self._validate_project_root, workspace, project)

    def _validate_project_root(self, workspace: Workspace, project: Project) -> Path:
        """Derive the only permitted business root from persisted directory fields."""
        directory_name = getattr(project, "directory_name", None)
        key = getattr(project, "directory_key", None)
        if not directory_name or not key:
            raise ProjectPathViolation
        try:
            return resolve_project_root(
                self.user_storage(workspace),
                project_id=project.id,
                directory_name=directory_name,
                directory_key=key,
                root_path=project.root_path,
            )
        except ProjectDirectoryMissing as error:
            raise ProjectStorageMissing from error
        except StoragePathViolation as error:
            raise ProjectPathViolation from error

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

    async def report_unmanaged(self) -> None:
        """Surface crash-leftover directories without claiming or deleting them."""
        for workspace in await self.maintenance_workspaces():
            storage = self.user_storage(workspace)
            if not await asyncio.to_thread(storage.project_root_dir.exists):
                continue
            records = await self._all_for_workspace(workspace)
            registered = {
                item.directory_name for item in records if item.directory_name
            }
            try:
                orphans = await asyncio.to_thread(
                    unmanaged_project_directories, storage, registered
                )
            except (OSError, StoragePathViolation):
                logger.warning("无法检查工作区 %s 的项目目录", workspace.id)
                continue
            if orphans:
                logger.warning(
                    "工作区 %s 存在未登记的项目目录：%s",
                    workspace.id,
                    "、".join(orphans),
                )

    async def _publish(self, workspace: Workspace) -> bool:
        """Publish one workspace's authorized projects. Failures stay retryable."""
        if not shared_engine():
            return await self._publish_all([workspace], shared=False)
        # The shared engine serves every owner, so its map is rebuilt from all
        # workspaces instead of dropping the other users' projects.
        return await self._publish_all(await self.maintenance_workspaces(), shared=True)

    async def _publish_all(
        self,
        workspaces: Sequence[Workspace],
        *,
        shared: bool,
        reset: bool = False,
    ) -> bool:
        """Publish an authorized project map, skipping unusable directories.

        A registered directory that is gone or escapes its workspace is
        reported and left out of the engine map. It never aborts the
        publication of the other projects, and it never gets recreated.
        """
        if not shared and len(workspaces) != 1:
            # One user's configuration must never receive another user's
            # projects, so an independent publication is always per workspace.
            logger.error("独立模式拒绝一次发布多个工作区的项目配置")
            return False
        storage = (
            SharedEngineStorage.for_root(self._data_root)
            if shared
            else self.user_storage(workspaces[0])
        )
        try:
            records = [
                (owner, item)
                for owner in workspaces
                for item in await self._all_for_workspace(owner)
            ]
            usable: list[Project] = []
            unusable: list[tuple[Workspace, Project]] = []
            for owner, item in records:
                if item.state in {"active", "provisioning"}:
                    try:
                        await self.project_root(owner, item)
                    except (ProjectPathViolation, ProjectStorageMissing) as error:
                        logger.warning(
                            "项目 %s 的目录不可用，暂不登记到引擎：%s", item.id, error
                        )
                        unusable.append((owner, item))
                        continue
                usable.append(item)
            await workspace_configs.sync_project_registry(
                storage,
                usable,
                shared=shared,
                reset=reset,
                main_root=storage.main_root if shared else None,
            )
            if unusable:
                # The remaining projects stay usable, but the durable flag keeps
                # the workspace retryable instead of looking fully synchronized.
                await self._mark_pending({owner.id for owner, _ in unusable})
        except (OSError, ValueError):
            return False
        return True

    async def _mark_pending(self, workspace_ids: set[str]) -> None:
        """Record that a workspace still needs its registry synchronized."""
        if not workspace_ids:
            return
        async with self._sessions() as session:
            await session.execute(
                update(Workspace)
                .where(Workspace.id.in_(workspace_ids))
                .values(sync_pending=True)
            )
            await session.commit()

    async def _require_usable(self, workspace: Workspace) -> None:
        """Refuse a synchronization that can not succeed yet.

        A registered directory that vanished is a recoverable state, not an
        engine failure: the workspace stays pending and the caller reports the
        missing directory explicitly.
        """
        for item in await self._all_for_workspace(workspace):
            if item.state in {"active", "provisioning"}:
                try:
                    await self.project_root(workspace, item)
                except (ProjectStorageMissing, ProjectPathViolation) as error:
                    await self._mark_pending({workspace.id})
                    raise ProjectStorageMissing from error

    async def _verify_registry(self, storage: object, resolved: dict[str, str]) -> None:
        """The engine registry must match the published projects exactly.

        A duplicated root, a missing registration or a row that points at a
        path the platform never published keeps the workspace pending instead
        of clearing it on a partial mapping.
        """
        rows = await read_project_registry(storage)
        if rows is None:
            raise ProjectRegistryUnavailable
        config = await workspace_configs.read(storage)
        entries = config.get("projects") if isinstance(config, dict) else None
        published: set[str] = set()
        if isinstance(entries, dict):
            for entry in entries.values():
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    published.add(registry_key(entry["path"]))
        # The shared engine's own empty main is published without a platform
        # project, so it may be registered but is never required. Nothing else
        # outside the platform's own publication may appear.
        allowed = set(published)
        seen: dict[str, str] = {}
        internals: set[int] = set()
        externals: set[str] = set()
        for internal, external, raw in rows:
            if not isinstance(raw, str) or type(internal) is not int or internal <= 0:
                raise ProjectRegistryUnavailable
            key = registry_key(raw)
            external_text = str(external)
            if (
                key not in allowed
                or key in seen
                or internal in internals
                or external_text in externals
            ):
                # Root, internal ID and external ID must all be unique: a
                # duplicated identity would route a request to another project.
                raise ProjectRegistryUnavailable
            seen[key] = external_text
            internals.add(internal)
            externals.add(external_text)
        # Every authorized project must be registered exactly once, and the
        # engine must not hold a row for a path the platform never published.
        if not set(resolved).issubset(seen):
            raise ProjectRegistryUnavailable
        if not set(seen).issubset(allowed):
            raise ProjectRegistryUnavailable
        for key, external in resolved.items():
            if seen.get(key) != external:
                raise ProjectRegistryUnavailable

    async def synchronize(self, workspace: Workspace) -> bool:
        async with self.coordinate(), self.lock(workspace):
            if not await self._publish(workspace):
                raise ProjectRegistryUnavailable
            await self._require_usable(workspace)
            storage = self.storage(workspace)
            if not self._runtime_ensure:
                return False
            runtime = await self._runtime_ensure(storage, self._data_root)
            if not runtime.get("running"):
                return False
            try:
                await sync_registry(runtime.get("url"))
                records = await self._all_for_workspace(workspace)
                ids = {}
                resolved: dict[str, str] = {}
                for item in records:
                    if item.state in {"active", "provisioning"}:
                        external = await self.resolve_memory_id(workspace, item)
                        if not external or external in ids.values():
                            raise ProjectRegistryUnavailable
                        ids[item.id] = external
                        root = await self.project_root(workspace, item)
                        resolved[registry_key(str(root))] = external
                await self._verify_registry(storage, resolved)
            except (ProjectStorageMissing, ProjectPathViolation) as error:
                # A vanished or escaping directory keeps the workspace pending
                # with an explicit, retryable error instead of a generic failure.
                await self._mark_pending({workspace.id})
                raise ProjectStorageMissing from error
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
        from memora.manager import runtime_active

        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            if (
                runtime_active(self.storage(workspace).engine_start_dir)
                and not self.lock(workspace).locked()
            ):
                try:
                    await self.synchronize(workspace)
                except (
                    ProjectRegistryUnavailable,
                    ProjectPathViolation,
                    ProjectStorageMissing,
                    OSError,
                    SQLAlchemyError,
                ):
                    # The durable flag remains set for the next pass. A missing
                    # or escaping directory must never stop the background loop.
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
