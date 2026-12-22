"""Workspace-scoped Project lifecycle use cases."""

import asyncio
import contextvars
import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.domain.projects import (
    AGENT_PREFIX,
    agent_project_name,
    directory_key,
    validate_agent_name,
    validate_project_name,
)
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.db.models import (
    Agent,
    AuditEvent,
    Project,
    ProjectAgentGrant,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.notes.views import read_project_registry, registry_key
from memora.infrastructure.project_storage import (
    ProjectDirectoryMissing,
    SharedEngineStorage,
    StorageCapabilityUnavailable,
    StorageConflict,
    StoragePathViolation,
    UserStorage,
    create_project_directory,
    directory_manifest,
    project_directory_occupied,
    relocation_matches,
    rename_project_directory,
    resolve_project_root,
    unmanaged_project_directories,
)
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    user_storage,
    workspace_storage,
)
from memora.infrastructure.runtime.registry import sync_registry, update_project_path
from memora.manager import (
    index_maintenance,
    provision_workspace_database,
    runtime_active,
)

logger = logging.getLogger(__name__)


class ProjectNotFound(Exception):
    """The requested project does not belong to the authenticated workspace."""


class ProjectStorageMissing(Exception):
    pass


class ProjectNameConflict(Exception):
    """The workspace already has a Project with this name."""


class ProjectTargetOccupied(ProjectNameConflict):
    """The target name or managed directory is already occupied."""


class ProjectVersionConflict(Exception):
    """The caller's expected Project revision is stale or the request is reused."""


class ProjectRenameBlocked(Exception):
    """A durable relocation task needs explicit attention before retrying."""


class ProjectRenameUnsupported(Exception):
    """The filesystem cannot perform an atomic no-replace directory move."""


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
        self._project_locks: dict[str, asyncio.Lock] = {}
        self._publication_scope: contextvars.ContextVar[frozenset[str]] = (
            contextvars.ContextVar("publication_scope", default=frozenset())
        )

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

    def publication_include(self) -> set[str]:
        """Project ids explicitly authorized by an in-flight verified move."""
        return set(self._publication_scope.get())

    @contextmanager
    def publication_scope(self, project_ids: set[str]):
        token = self._publication_scope.set(frozenset(project_ids))
        try:
            yield
        finally:
            self._publication_scope.reset(token)

    @asynccontextmanager
    async def project_gate(self, project_id: str) -> AsyncIterator[None]:
        """Serialize a relocation with drains and project-scoped file access."""
        async with self._project_locks.setdefault(str(project_id), asyncio.Lock()):
            yield

    @asynccontextmanager
    async def project_gates(self, project_ids: Sequence[str]) -> AsyncIterator[None]:
        """Hold several project gates in a stable order to avoid deadlocks."""
        async with AsyncExitStack() as stack:
            for project_id in sorted({str(value) for value in project_ids}):
                await stack.enter_async_context(self.project_gate(project_id))
            yield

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

    @staticmethod
    def _snapshot_project(project: Project) -> str:
        created_at = project.created_at
        return json.dumps(
            {
                "id": project.id,
                "workspace_id": project.workspace_id,
                "name": project.name,
                "memory_project_name": project.memory_project_name,
                "root_path": project.root_path,
                "directory_name": project.directory_name,
                "directory_key": project.directory_key,
                "memory_project_id": project.memory_project_id,
                "is_default": project.is_default,
                "visibility": project.visibility,
                "state": project.state,
                "owner_agent_id": project.owner_agent_id,
                "request_id": project.request_id,
                "permission_version": project.permission_version,
                "revision": project.revision,
                "created_at": created_at.isoformat() if created_at else None,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _detached_project(task: ProjectRenameTask) -> Project:
        if not task.result:
            raise ProjectRenameBlocked
        data = json.loads(task.result)
        created_at = data.pop("created_at", None)
        project = Project(**data)
        if isinstance(created_at, str):
            project.created_at = datetime.fromisoformat(created_at)
        return project

    @staticmethod
    def _target_name(project: Project, raw_name: str) -> tuple[str, str | None]:
        if project.visibility == "agent_private":
            raw = raw_name
            if raw.startswith(AGENT_PREFIX):
                raw = raw[len(AGENT_PREFIX) :]
            agent_name = validate_agent_name(raw)
            return agent_project_name(agent_name), agent_name
        return validate_project_name(raw_name), None

    async def _pending_task_for_project(
        self, workspace: Workspace, project_id: str
    ) -> ProjectRenameTask | None:
        async with self._sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask)
                .where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.project_id == str(project_id),
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .order_by(ProjectRenameTask.created_at.desc())
                .limit(1)
            )

    async def _task_for_request(
        self, workspace: Workspace, request_id: str
    ) -> ProjectRenameTask | None:
        async with self._sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.request_id == request_id,
                )
            )

    async def _ensure_target_available(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        target_directory: str,
        *,
        move_directory: bool,
    ) -> None:
        target_name_key = directory_key(target_name)
        target_directory_key = directory_key(target_directory)
        for item in await self._all_for_workspace(workspace):
            if item.id == project.id:
                continue
            if directory_key(item.name) == target_name_key:
                raise ProjectTargetOccupied
            if move_directory and item.directory_key == target_directory_key:
                raise ProjectTargetOccupied

    @staticmethod
    def _temporary_name(storage: UserStorage, source: str, target: str) -> str:
        for _ in range(8):
            candidate = f"memora-rename-{uuid4().hex}"
            if candidate in {source, target}:
                continue
            if not project_directory_occupied(storage, candidate, ignore=source):
                return candidate
        raise ProjectRenameBlocked

    async def _recover_task_locked(self, workspace: Workspace, task_id: str) -> None:
        async with self._sessions() as session:
            task = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task_id,
                )
            )
            if task is None:
                return
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == task.project_id,
                )
            )
            if project is None:
                return
            if task.stage in {"completed", "rolled_back", "blocked"}:
                return
            stage = task.stage
            move_directory = bool(task.move_directory)
            source_name = task.source_name
            target_name = task.target_name
            source_directory = task.source_directory
            target_directory = task.target_directory
            temporary_directory = task.temporary_directory
            expected_revision = task.expected_revision
            applied_revision = task.applied_revision
            manifest = task.manifest
            committed = (
                applied_revision is not None
                and project.revision == applied_revision
                and project.name == target_name
                and project.directory_name == target_directory
            )
            uncommitted = (
                project.revision == expected_revision
                and project.name == source_name
                and project.directory_name == source_directory
            )
        if not move_directory:
            await self._set_task_stage(
                workspace, task_id, "rolled_back" if uncommitted else "blocked"
            )
            return
        if not committed and not uncommitted:
            await self._set_task_stage(workspace, task_id, "blocked")
            return
        if committed:
            if stage != "committed":
                await self._set_task_stage(workspace, task_id, "blocked")
                return
            try:
                await self._finish_committed_task(workspace, task)
            except ProjectRenameBlocked:
                # The project is quarantined. Recovery of other tasks continues.
                return
            return
        if stage not in {"prepared", "directory_moved"}:
            await self._set_task_stage(workspace, task_id, "blocked")
            return

        storage = self.user_storage(workspace)
        if not await self._move_intact(workspace, task, at_source=True):
            # Restore only the single proven copy, including an interrupted
            # first leg of a case-only move.
            if await self._move_intact(workspace, task):
                current = target_directory
            elif temporary_directory and await asyncio.to_thread(
                relocation_matches,
                storage,
                temporary_directory,
                source_directory,
                target_directory,
                manifest,
            ):
                current = temporary_directory
            else:
                await self._set_task_stage(workspace, task_id, "blocked")
                return
            try:
                restore_temp = None
                if directory_key(current) == directory_key(source_directory):
                    restore_temp = await asyncio.to_thread(
                        self._temporary_name, storage, current, source_directory
                    )
                await asyncio.to_thread(
                    rename_project_directory,
                    storage,
                    current,
                    source_directory,
                    temporary_name=restore_temp,
                )
            except (OSError, ValueError, ProjectRenameBlocked):
                await self._set_task_stage(workspace, task_id, "blocked")
                return
        await self._finish_rollback(workspace, task)

    async def _move_intact(
        self, workspace: Workspace, task: ProjectRenameTask, *, at_source: bool = False
    ) -> bool:
        expected, other = task.target_directory, task.source_directory
        if at_source:
            expected, other = other, expected
        return await asyncio.to_thread(
            relocation_matches,
            self.user_storage(workspace),
            expected,
            other,
            task.temporary_directory,
            task.manifest,
        )

    async def _finish_rollback(
        self, workspace: Workspace, task: ProjectRenameTask
    ) -> bool:
        intact = await self._move_intact(workspace, task, at_source=True)
        await self._set_task_stage(
            workspace, task.id, "rolled_back" if intact else "blocked"
        )
        if not intact:
            await self._publish(workspace)
        return intact

    async def _block_move(self, workspace: Workspace, task_id: str) -> None:
        await self._set_task_stage(workspace, task_id, "blocked")
        await self._publish(workspace)
        raise ProjectRenameBlocked

    async def _set_task_stage(
        self, workspace: Workspace, task_id: str, stage: str
    ) -> None:
        async with self._sessions() as session:
            task = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task_id,
                )
            )
            if task is None:
                return
            task.stage = stage
            task.updated_at = datetime.now(UTC)
            await session.commit()

    async def _finish_committed_task(
        self, workspace: Workspace, task: ProjectRenameTask, *, restart: bool = False
    ) -> bool:
        """Finish the initial request and interrupted registrations identically."""
        async with self._sessions() as session:
            project = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == task.project_id,
                    Project.state == "active",
                    Project.revision == task.applied_revision,
                    Project.name == task.target_name,
                    Project.directory_name == task.target_directory,
                )
            )
        if (
            project is None
            or (
                task.source_memory_project_id
                and project.memory_project_id
                and project.memory_project_id != task.source_memory_project_id
            )
            or not await self._move_intact(workspace, task)
        ):
            await self._block_move(workspace, task.id)
        storage = self.storage(workspace)
        running = restart or runtime_active(storage.engine_start_dir)
        try:
            with self.publication_scope({task.project_id}):
                if running or task.source_memory_project_id:
                    if not await self._synchronize_locked(workspace, relocation=task):
                        return False
                elif not await self._publish(
                    workspace, include_project_ids={task.project_id}
                ):
                    return False
        except (
            ProjectRegistryUnavailable,
            ProjectStorageMissing,
            ProjectPathViolation,
            ValueError,
            OSError,
        ):
            # A failed HTTP call may already have updated BM. Preserve the
            # committed task and original UUID for idempotent reconciliation.
            return False
        finally:
            if (
                not running
                and task.source_memory_project_id
                and runtime_active(storage.engine_start_dir)
            ):
                # Only a previously registered idle project needs a temporary
                # process to update its existing upstream path.
                async with index_maintenance(storage):
                    pass

        async with self._sessions() as session:
            row = await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == workspace.id,
                    ProjectRenameTask.id == task.id,
                    ProjectRenameTask.stage == "committed",
                )
            )
            if row is None:
                return False
            if not row.result:
                project = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == workspace.id,
                        Project.id == row.project_id,
                    )
                )
                if project is None:
                    return False
                row.result = self._snapshot_project(project)
            if not await self._move_intact(workspace, row):
                await session.rollback()
                await self._block_move(workspace, task.id)
            row.stage = "completed"
            row.updated_at = datetime.now(UTC)
            await session.commit()
        return True

    async def rename(
        self,
        workspace: Workspace,
        project_id: str,
        raw_name: str,
        *,
        move_directory: bool,
        expected_version: int,
        request_id: str,
    ) -> Project:
        try:
            normalized_id = str(UUID(project_id))
        except (ValueError, TypeError) as error:
            raise ProjectNotFound from error
        async with (
            self.coordinate(),
            self.lock(workspace),
            self.project_gate(normalized_id),
        ):
            project = await self.get_active(workspace, normalized_id)
            if project.revision != expected_version:
                # A duplicate completed request still returns its original result.
                existing_for_version = await self._task_for_request(
                    workspace, request_id
                )
                if existing_for_version is None:
                    raise ProjectVersionConflict
            target_name, agent_name = self._target_name(project, raw_name)
            target_directory = target_name
            pending_for_project = await self._pending_task_for_project(
                workspace, normalized_id
            )
            if (
                pending_for_project is not None
                and pending_for_project.request_id != request_id
            ):
                raise ProjectRenameBlocked
            existing = await self._task_for_request(workspace, request_id)
            if existing is not None:
                if (
                    existing.project_id != project.id
                    or existing.target_name != target_name
                    or bool(existing.move_directory) != bool(move_directory)
                ):
                    raise ProjectVersionConflict
                # A still-recoverable task only replays with its original
                # revision; a finished or stopped task accepts the project's
                # current revision so the registration can be retried.
                if (
                    existing.stage not in {"completed", "committed", "blocked"}
                    and existing.expected_revision != expected_version
                ):
                    raise ProjectVersionConflict
                if existing.stage == "completed":
                    # A completed relocation is a terminal snapshot: later
                    # normal note changes must not break idempotent replay.
                    return self._detached_project(existing)
                if existing.stage == "blocked":
                    raise ProjectRenameBlocked
                if existing.stage == "committed":
                    if not await self._finish_committed_task(workspace, existing):
                        raise ProjectRegistryUnavailable
                    refreshed = await self._task_for_request(workspace, request_id)
                    if refreshed is None:
                        raise ProjectRenameBlocked
                    return self._detached_project(refreshed)
                await self._recover_task_locked(workspace, existing.id)
                existing = await self._task_for_request(workspace, request_id)
                if existing is None:
                    raise ProjectRenameBlocked
                if existing.stage == "completed":
                    return self._detached_project(existing)
                if existing.stage == "blocked":
                    raise ProjectRenameBlocked
                if existing.stage != "rolled_back":
                    raise ProjectRenameBlocked
                project = await self.get_active(workspace, normalized_id)
                if project.revision != expected_version:
                    raise ProjectVersionConflict
            elif project.revision != expected_version:
                raise ProjectVersionConflict

            await self._ensure_target_available(
                workspace,
                project,
                target_name,
                target_directory,
                move_directory=move_directory,
            )
            if not move_directory or target_directory == project.directory_name:
                return await self._rename_display(
                    workspace,
                    project,
                    target_name,
                    agent_name,
                    expected_version,
                    request_id,
                    existing,
                    move_directory=move_directory,
                )
            return await self._rename_with_directory(
                workspace,
                project,
                target_name,
                target_directory,
                agent_name,
                expected_version,
                request_id,
                existing,
            )

    async def _rename_display(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        agent_name: str | None,
        expected_version: int,
        request_id: str,
        existing: ProjectRenameTask | None,
        *,
        move_directory: bool = False,
    ) -> Project:
        task_id = existing.id if existing else str(uuid4())
        async with self._sessions() as session:
            project_row = await session.scalar(
                select(Project).where(
                    Project.workspace_id == workspace.id,
                    Project.id == project.id,
                )
            )
            if project_row is None or project_row.revision != expected_version:
                raise ProjectVersionConflict
            task = (
                await session.scalar(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.id == task_id,
                    )
                )
                if existing is not None
                else None
            )
            if task is None:
                task = ProjectRenameTask(
                    id=task_id,
                    workspace_id=workspace.id,
                    project_id=project.id,
                    request_id=request_id,
                )
                session.add(task)
            task.source_name = project_row.name
            task.target_name = target_name
            task.source_directory = project_row.directory_name or ""
            task.target_directory = project_row.directory_name or ""
            task.temporary_directory = None
            task.move_directory = move_directory
            task.expected_revision = expected_version
            task.applied_revision = expected_version + 1
            task.stage = "completed"
            task.manifest = None
            task.result = None
            task.updated_at = datetime.now(UTC)
            project_row.name = target_name
            project_row.revision = expected_version + 1
            if agent_name and project_row.owner_agent_id:
                agent = await session.get(Agent, project_row.owner_agent_id)
                if agent is None:
                    raise ProjectRenameBlocked
                agent.name = agent_name
            session.add(
                AuditEvent(
                    workspace_id=workspace.id,
                    actor_id=workspace.owner_id,
                    actor_type="user",
                    project_id=project_row.id,
                    action="project.rename",
                    result="success",
                )
            )
            await session.flush()
            await session.refresh(project_row)
            task.result = self._snapshot_project(project_row)
            await session.commit()
        return await self.get_active(workspace, project.id)

    async def _source_binding(
        self, workspace: Workspace, project: Project, source: Path
    ) -> str | None:
        """Never use a client-supplied or stale upstream UUID for a path change."""
        rows = await read_project_registry(self.storage(workspace))
        if rows is None:
            if project.memory_project_id:
                raise ProjectRegistryUnavailable
            return None
        matches = [external for _, external, path in rows if Path(path) == source]
        if not matches and not project.memory_project_id:
            return None
        if len(matches) != 1 or matches[0] != project.memory_project_id:
            # An auto-registered project needs ordinary sync to confirm the
            # platform binding before it can be moved.
            raise ProjectRegistryUnavailable
        try:
            external = str(UUID(matches[0]))
        except (TypeError, ValueError, AttributeError) as error:
            raise ProjectRegistryUnavailable from error
        if sum(row[1] == external for row in rows) != 1:
            raise ProjectRegistryUnavailable
        return external

    async def _update_binding(
        self, workspace: Workspace, task: ProjectRenameTask, url: object
    ) -> None:
        """Only patch the saved binding at its proven source or destination."""
        storage = self.user_storage(workspace)
        source = storage.project_root(task.source_directory)
        target = storage.project_root(task.target_directory)
        external = task.source_memory_project_id
        rows = await read_project_registry(self.storage(workspace))
        if not external or rows is None:
            raise ProjectRegistryUnavailable
        paths = [Path(raw) for _, eid, raw in rows if eid == external]
        if (
            len(paths) != 1
            or paths[0] not in {source, target}
            or any(
                Path(raw) in {source, target} and eid != external
                for _, eid, raw in rows
            )
        ):
            raise ProjectRegistryUnavailable
        # On Windows Path equality alone cannot distinguish a case-only move.
        if paths[0].name != target.name:
            await update_project_path(url, external, target)

    async def _rename_with_directory(
        self,
        workspace: Workspace,
        project: Project,
        target_name: str,
        target_directory: str,
        agent_name: str | None,
        expected_version: int,
        request_id: str,
        existing: ProjectRenameTask | None,
    ) -> Project:
        storage = self.user_storage(workspace)
        runtime_storage = self.storage(workspace)
        if await self._pending_binding(workspace):
            # A config sync for this move would drop the previous binding.
            raise ProjectRegistryUnavailable
        source_root = await self.project_root(workspace, project)
        try:
            manifest = await asyncio.to_thread(directory_manifest, source_root)
        except (ValueError, OSError) as error:
            raise ProjectRenameBlocked from error
        external = await self._source_binding(workspace, project, source_root)
        try:
            occupied = await asyncio.to_thread(
                project_directory_occupied,
                storage,
                target_directory,
                ignore=project.directory_name,
            )
        except StorageConflict as error:
            raise ProjectTargetOccupied from error
        except StoragePathViolation as error:
            raise ProjectPathViolation from error
        if occupied:
            raise ProjectTargetOccupied
        case_only = target_directory != project.directory_name and directory_key(
            target_directory
        ) == directory_key(project.directory_name)
        temporary_name = (
            await asyncio.to_thread(
                self._temporary_name,
                storage,
                str(project.directory_name),
                target_directory,
            )
            if case_only
            else None
        )
        task_id = existing.id if existing else str(uuid4())
        was_running = runtime_active(
            getattr(runtime_storage, "engine_start_dir", runtime_storage)
        )
        target_path = storage.project_root(target_directory)
        async with AsyncExitStack() as stack:
            # The maintenance mutex is held even when the engine is idle so a
            # concurrent start or shared-engine restart cannot spawn a runtime
            # on top of the moving directory.
            try:
                await stack.enter_async_context(index_maintenance(runtime_storage))
            except RuntimeError as error:
                raise ProjectRenameBlocked from error
            async with self._sessions() as session:
                task = (
                    await session.scalar(
                        select(ProjectRenameTask).where(
                            ProjectRenameTask.workspace_id == workspace.id,
                            ProjectRenameTask.id == task_id,
                        )
                    )
                    if existing is not None
                    else None
                )
                if task is None:
                    task = ProjectRenameTask(
                        id=task_id,
                        workspace_id=workspace.id,
                        project_id=project.id,
                        request_id=request_id,
                    )
                    session.add(task)
                task.source_name = project.name
                task.target_name = target_name
                task.source_directory = str(project.directory_name)
                task.source_memory_project_id = external
                task.target_directory = target_directory
                task.temporary_directory = temporary_name
                task.move_directory = True
                task.expected_revision = expected_version
                task.applied_revision = None
                task.stage = "prepared"
                task.manifest = manifest
                task.result = None
                task.updated_at = datetime.now(UTC)
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == workspace.id)
                    .values(sync_pending=True)
                )
                await session.commit()
            try:
                await asyncio.to_thread(
                    rename_project_directory,
                    storage,
                    str(project.directory_name),
                    target_directory,
                    temporary_name=temporary_name,
                )
            except StorageCapabilityUnavailable as error:
                if not await self._finish_rollback(workspace, task):
                    raise ProjectRenameBlocked from error
                raise ProjectRenameUnsupported from error
            except (ValueError, OSError) as error:
                await self._set_task_stage(workspace, task_id, "blocked")
                await self._publish(workspace)
                if isinstance(error, StorageConflict):
                    raise ProjectTargetOccupied from error
                raise ProjectRenameBlocked from error
            await self._set_task_stage(workspace, task_id, "directory_moved")
            async with self._sessions() as session:
                project_row = await session.scalar(
                    select(Project).where(
                        Project.workspace_id == workspace.id,
                        Project.id == project.id,
                    )
                )
                if project_row is None or project_row.revision != expected_version:
                    raise ProjectVersionConflict
                task_row = await session.scalar(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.id == task_id,
                    )
                )
                if task_row is None:
                    raise ProjectRenameBlocked
                project_row.name = target_name
                project_row.directory_name = target_directory
                project_row.directory_key = directory_key(target_directory)
                project_row.root_path = str(target_path)
                project_row.memory_project_id = None
                project_row.revision = expected_version + 1
                if agent_name and project_row.owner_agent_id:
                    agent = await session.get(Agent, project_row.owner_agent_id)
                    if agent is None:
                        raise ProjectRenameBlocked
                    agent.name = agent_name
                task_row.stage = "committed"
                task_row.applied_revision = expected_version + 1
                task_row.updated_at = datetime.now(UTC)
                session.add(
                    AuditEvent(
                        workspace_id=workspace.id,
                        actor_id=workspace.owner_id,
                        actor_type="user",
                        project_id=project_row.id,
                        action="project.rename",
                        result="success",
                    )
                )
                await session.flush()
                await session.refresh(project_row)
                task_row.result = self._snapshot_project(project_row)
                # Last check inside the transaction, after directory_moved and
                # the staged Project, Agent and audit changes. Roll them all
                # back before writing the durable blocked state separately.
                if not await self._move_intact(workspace, task_row):
                    await session.rollback()
                    await self._block_move(workspace, task_id)
                await self._commit(session, workspace)
        if not await self._finish_committed_task(
            workspace, task_row, restart=was_running
        ):
            raise ProjectRegistryUnavailable
        return await self.get_active(workspace, project.id)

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

    async def rename_task_pending(self, project_id: str) -> bool:
        """Whether this Project is frozen by an unresolved relocation task."""
        async with self._sessions() as session:
            found = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.project_id == str(project_id),
                    ProjectRenameTask.stage.in_(
                        ("prepared", "directory_moved", "committed", "blocked")
                    ),
                )
                .limit(1)
            )
        return found is not None

    async def _unresolved_project_ids(self, workspace_ids: set[str]) -> set[str]:
        """Projects with a durable relocation task still awaiting resolution."""
        if not workspace_ids or self._sessions is None:
            return set()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ProjectRenameTask.project_id).where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed", "blocked")
                        ),
                    )
                )
            ).all()
        return {row[0] for row in rows}

    async def _publish(
        self, workspace: Workspace, *, include_project_ids: set[str] | None = None
    ) -> bool:
        """Publish one workspace's authorized projects. Failures stay retryable."""
        if not shared_engine():
            return await self._publish_all(
                [workspace], shared=False, include_project_ids=include_project_ids
            )
        # The shared engine serves every owner, so its map is rebuilt from all
        # workspaces instead of dropping the other users' projects.
        return await self._publish_all(
            await self.maintenance_workspaces(),
            shared=True,
            include_project_ids=include_project_ids,
        )

    async def _publish_all(
        self,
        workspaces: Sequence[Workspace],
        *,
        shared: bool,
        reset: bool = False,
        include_project_ids: set[str] | None = None,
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
            unresolved: set[str] = await self._unresolved_project_ids(
                {owner.id for owner in workspaces}
            )
            include = include_project_ids or set()
            usable: list[Project] = []
            unusable: list[tuple[Workspace, Project]] = []
            for owner, item in records:
                if item.state in {"active", "provisioning"}:
                    if item.id in unresolved - include:
                        # An unresolved relocation task must not expose its
                        # directory to the engine until ownership is proven.
                        logger.warning(
                            "项目 %s 存在未决迁移任务，暂不登记到引擎", item.id
                        )
                        unusable.append((owner, item))
                        continue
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

    async def _require_usable(
        self, workspace: Workspace, *, skip: set[str] | None = None
    ) -> None:
        """Refuse a synchronization that can not succeed yet.

        A registered directory that vanished is a recoverable state, not an
        engine failure: the workspace stays pending and the caller reports the
        missing directory explicitly.
        """
        for item in await self._all_for_workspace(workspace):
            if item.state in {"active", "provisioning"} and (
                not skip or item.id not in skip
            ):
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

    async def _pending_binding(self, workspace: Workspace) -> ProjectRenameTask | None:
        """BM removes projects omitted from a config sync, across all shared tenants."""
        query = select(ProjectRenameTask).where(
            ProjectRenameTask.stage == "committed",
            ProjectRenameTask.source_memory_project_id.is_not(None),
        )
        if not shared_engine():
            query = query.where(ProjectRenameTask.workspace_id == workspace.id)
        async with self._sessions() as session:
            return await session.scalar(query.limit(1))

    async def synchronize(self, workspace: Workspace) -> bool:
        async with self.coordinate(), self.lock(workspace):
            task = await self._pending_binding(workspace)
            if task is None:
                return await self._synchronize_locked(workspace)
            if task.workspace_id != workspace.id:
                return False
            # Retry under the owning project's gate before any general sync
            # can remove the original UUID and its index.
            async with self.project_gate(task.project_id):
                try:
                    if not await self._finish_committed_task(workspace, task):
                        return False
                except ProjectRenameBlocked:
                    return False
            return not await self._unresolved_project_ids({workspace.id})

    async def _synchronize_locked(
        self, workspace: Workspace, *, relocation: ProjectRenameTask | None = None
    ) -> bool:
        pending = await self._unresolved_project_ids({workspace.id})
        include = {relocation.project_id} if relocation else set()
        skip = pending - include
        if not await self._publish(workspace, include_project_ids=include):
            raise ProjectRegistryUnavailable
        await self._require_usable(workspace, skip=skip)
        storage = self.storage(workspace)
        if not self._runtime_ensure:
            return False
        runtime = await self._runtime_ensure(storage, self._data_root)
        if not runtime.get("running"):
            return False
        try:
            if relocation:
                if not await self._move_intact(workspace, relocation):
                    await self._block_move(workspace, relocation.id)
                if relocation.source_memory_project_id:
                    await self._update_binding(
                        workspace, relocation, runtime.get("url")
                    )
            await sync_registry(runtime.get("url"))
            records = await self._all_for_workspace(workspace)
            ids = {}
            resolved: dict[str, str] = {}
            for item in records:
                if item.id in skip:
                    continue
                if item.state in {"active", "provisioning"}:
                    external = await self.resolve_memory_id(workspace, item)
                    if not external or external in ids.values():
                        raise ProjectRegistryUnavailable
                    if (
                        relocation
                        and item.id == relocation.project_id
                        and relocation.source_memory_project_id
                        and external != relocation.source_memory_project_id
                    ):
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
                if item.id in skip:
                    continue
                values = (
                    {"state": "active", "memory_project_id": ids[item.id]}
                    if item.id in ids
                    else {"state": "deleted", "is_default": False}
                )
                await session.execute(
                    update(Project)
                    .where(Project.workspace_id == workspace.id, Project.id == item.id)
                    .values(**values)
                )
            await session.execute(
                update(Workspace)
                .where(Workspace.id == workspace.id)
                .values(sync_pending=bool(skip))
            )
            await session.commit()
        return bool(include) or not skip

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
        """Recover interrupted transitions, restoring idle engines after bound moves."""
        async with self._sessions() as session:
            tasks = list(
                await session.scalars(
                    select(ProjectRenameTask)
                    .where(
                        ProjectRenameTask.stage.in_(
                            ("prepared", "directory_moved", "committed")
                        )
                    )
                    .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
                )
            )
        for task in tasks:
            async with self._sessions() as session:
                workspace = await session.get(Workspace, task.workspace_id)
            if workspace is None:
                continue
            async with (
                self.coordinate(),
                self.lock(workspace),
                self.project_gate(task.project_id),
            ):
                await self._recover_task_locked(workspace, task.id)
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
