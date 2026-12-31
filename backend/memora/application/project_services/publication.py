"""Project registry publication and startup safety gates."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import stat
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.application.ports.engine import (
    KnowledgeEngine,
    ProjectRegistrationSpec,
)
from memora.application.project_services import (
    RECOVERABLE_RENAME_STAGES,
    UNRESOLVED_RENAME_STAGES,
    registry_key,
)
from memora.domain.engine import EngineError, EngineScope
from memora.infrastructure.db.models import (
    Agent,
    Project,
    ProjectOwnershipEvidence,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
    directory_root_identity,
    manifest_root_identity,
)
from memora.infrastructure.runtime.layout import shared_name

# Preserve the existing logger channel so log filters and diagnostics stay uniform.
logger = logging.getLogger("memora.application.projects")


def _startup_directory_issue(path: Path) -> str | None:
    if path.is_symlink() or path.is_junction():
        return "symlink"
    try:
        info = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return "missing"
    if not stat.S_ISDIR(info.st_mode):
        return "not_directory"
    return None


def _path_link_and_exists(path: Path) -> tuple[bool, bool]:
    return (path.is_symlink(), path.exists())


@dataclass(frozen=True)
class PreservedProjectEntry:
    """An existing engine entry kept while another project is coordinated."""

    id: str
    state: str
    memory_project_name: str
    root_path: str
    is_default: bool


SharedModeFn = Callable[[], bool]
ScopeForFn = Callable[[Workspace | None, object, bool], EngineScope]
MaintenanceWorkspacesFn = Callable[[], Awaitable[list[Workspace]]]
AllForWorkspaceFn = Callable[[Workspace], Awaitable[list[Project]]]
UserStorageFn = Callable[[Workspace], UserStorage]
ProjectRootFn = Callable[[Workspace, Project], Awaitable[Path]]
ConfigReadFn = Callable[[Workspace | None, object, bool], Awaitable[dict[str, object]]]
ConfigUpdateFn = Callable[
    [Workspace | None, object, dict[str, object], bool],
    Awaitable[dict[str, object]],
]
ConfigInitializeFn = Callable[
    [Workspace | None, object, Path, dict[str, str], bool], Awaitable[None]
]
RegisteredPathKeysFn = Callable[[Workspace | None, object, bool], Awaitable[set[str]]]
RegisteredEntriesFn = Callable[
    [Workspace | None, object, bool], Awaitable[dict[str, tuple[str, str]]]
]
MarkPendingFn = Callable[[set[str]], Awaitable[None]]
PublishWorkspaceFn = Callable[[Workspace, set[str] | None], Awaitable[bool]]
PublishAllFn = Callable[
    [Sequence[Workspace], bool, bool, set[str] | None], Awaitable[bool]
]


class ProjectPublicationService:
    """Build and publish authorized engine project maps and startup safety checks."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None,
        data_root: Path,
        engine: Callable[[], KnowledgeEngine],
        is_shared_engine: SharedModeFn,
        scope_for: ScopeForFn,
        maintenance_workspaces: MaintenanceWorkspacesFn,
        all_for_workspace: AllForWorkspaceFn,
        user_storage: UserStorageFn,
        project_root: ProjectRootFn,
        config_read: ConfigReadFn,
        config_update: ConfigUpdateFn,
        config_initialize: ConfigInitializeFn,
        registered_path_keys: RegisteredPathKeysFn,
        registered_entries: RegisteredEntriesFn,
        registry_unavailable_error: type[Exception],
        missing_error: type[Exception],
        path_violation_error: type[Exception],
        mark_pending_hook: MarkPendingFn | None = None,
        publish_workspace_hook: PublishWorkspaceFn | None = None,
        publish_all_hook: PublishAllFn | None = None,
    ) -> None:
        self._sessions = session_factory
        self._data_root = data_root
        self._engine = engine
        self._is_shared_engine = is_shared_engine
        self._scope_for = scope_for
        self._maintenance_workspaces = maintenance_workspaces
        self._all_for_workspace = all_for_workspace
        self._user_storage = user_storage
        self._project_root = project_root
        self._config_read = config_read
        self._config_update = config_update
        self._config_initialize = config_initialize
        self._registered_path_keys = registered_path_keys
        self._registered_entries = registered_entries
        self._registry_unavailable_error = registry_unavailable_error
        self._recoverable_root_errors: tuple[type[BaseException], ...] = (
            path_violation_error,
            missing_error,
        )
        self._mark_pending_fn: MarkPendingFn = mark_pending_hook or self.mark_pending
        self._publish_workspace_fn: PublishWorkspaceFn = (
            publish_workspace_hook or self._default_publish_workspace
        )
        self._publish_all_fn: PublishAllFn = (
            publish_all_hook or self._default_publish_all
        )

    async def _default_publish_workspace(
        self, workspace: Workspace, include_project_ids: set[str] | None = None
    ) -> bool:
        return await self.publish(workspace, include_project_ids=include_project_ids)

    async def _default_publish_all(
        self,
        workspaces: Sequence[Workspace],
        shared: bool,
        reset: bool,
        include_project_ids: set[str] | None = None,
    ) -> bool:
        return await self.publish_all(
            workspaces,
            shared=shared,
            reset=reset,
            include_project_ids=include_project_ids,
        )

    async def unresolved_project_ids(self, workspace_ids: set[str]) -> set[str]:
        """Projects with a durable relocation task still awaiting resolution."""
        if not workspace_ids or self._sessions is None:
            return set()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ProjectRenameTask.project_id).where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
                    )
                )
            ).all()
        return {row[0] for row in rows}

    async def recoverable_unresolved_project_ids(
        self, workspace_ids: set[str]
    ) -> set[str]:
        """Projects whose relocation is still auto-recoverable (``blocked`` excluded)."""
        if not workspace_ids or self._sessions is None:
            return set()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(ProjectRenameTask.project_id).where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(RECOVERABLE_RENAME_STAGES),
                    )
                )
            ).all()
        return {row[0] for row in rows}

    async def pending_tasks(self, workspace_ids: set[str]) -> list[ProjectRenameTask]:
        """All unresolved relocation tasks for the workspaces being published."""
        if not workspace_ids or self._sessions is None:
            return []
        async with self._sessions() as session:
            return list(
                await session.scalars(
                    select(ProjectRenameTask)
                    .where(
                        ProjectRenameTask.workspace_id.in_(workspace_ids),
                        ProjectRenameTask.stage.in_(UNRESOLVED_RENAME_STAGES),
                    )
                    .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
                )
            )

    async def has_pending_relocation_bindings(self, storage: object) -> bool:
        """Whether a still-recoverable task protects an upstream UUID at startup."""
        if self._sessions is None:
            return False
        if isinstance(storage, SharedEngineStorage):
            workspace_ids = {ws.id for ws in await self._maintenance_workspaces()}
        elif isinstance(storage, UserStorage):
            workspace_ids = {
                ws.id
                for ws in await self._maintenance_workspaces()
                if self._user_storage(ws) == storage
            }
        else:
            return False
        if not workspace_ids:
            return False
        async with self._sessions() as session:
            found = await session.scalar(
                select(ProjectRenameTask.id)
                .where(
                    ProjectRenameTask.workspace_id.in_(workspace_ids),
                    ProjectRenameTask.stage.in_(RECOVERABLE_RENAME_STAGES),
                    ProjectRenameTask.source_memory_project_id.is_not(None),
                    ProjectRenameTask.source_memory_project_id != "",
                )
                .limit(1)
            )
        return found is not None

    async def project_id_for_registered_key(self, key: str) -> str | None:
        """Resolve a registered path key to its platform project ID for logging."""
        if self._sessions is None:
            return None
        try:
            async with self._sessions() as session:
                for project_id, root_path in (
                    await session.execute(select(Project.id, Project.root_path))
                ).all():
                    if not root_path:
                        continue
                    try:
                        if registry_key(str(root_path)) == key:
                            return str(project_id)
                    except (OSError, RuntimeError, ValueError):
                        continue
                tasks = (
                    await session.execute(
                        select(
                            ProjectRenameTask.project_id,
                            ProjectRenameTask.source_directory,
                            ProjectRenameTask.target_directory,
                            Workspace,
                        ).join(
                            Workspace,
                            Workspace.id == ProjectRenameTask.workspace_id,
                        )
                    )
                ).all()
                for project_id, source_dir, target_dir, workspace in tasks:
                    storage = self._user_storage(workspace)
                    for name in (source_dir, target_dir):
                        if not name:
                            continue
                        try:
                            candidate = str(storage.project_root(name))
                            if registry_key(candidate) == key:
                                return str(project_id)
                        except (OSError, RuntimeError, ValueError):
                            continue
        except SQLAlchemyError:
            return None
        return None

    async def engine_start_safe(
        self,
        storage: object,
        workspace: Workspace | None = None,
        *,
        shared: bool = False,
    ) -> bool:
        """Whether an engine process may start without recreating a directory."""
        main_root = getattr(storage, "main_root", None)
        try:
            main_key = registry_key(str(main_root)) if main_root is not None else None
        except (OSError, RuntimeError):
            main_key = None
        try:
            entries = await self._registered_entries(workspace, storage, shared)
        except (EngineError, OSError, ValueError):
            logger.warning("Project registry readback unavailable; startup deferred")
            return False
        for key, (_, raw_path) in entries.items():
            if main_key is not None and key == main_key:
                # Basic Memory's own empty main project; it is recreated by the
                # engine itself and carries no platform data to lose.
                continue
            path = Path(raw_path)
            try:
                reason = await asyncio.to_thread(_startup_directory_issue, path)
            except (OSError, ValueError):
                return False
            if reason is not None:
                project_id = await self.project_id_for_registered_key(key)
                if project_id:
                    logger.warning(
                        "项目 %s 登记目录不可用（%s），暂不启动引擎",
                        project_id,
                        reason,
                    )
                else:
                    logger.warning("登记目录不可用（%s），暂不启动引擎", reason)
                return False
        return True

    async def preserved_entry(
        self,
        workspace: Workspace,
        project: Project,
        raw_entries: dict[str, tuple[str, str]],
        tasks: Sequence[ProjectRenameTask],
    ) -> tuple[str, PreservedProjectEntry | None]:
        """Keep an omitted project's existing engine entry without retrusting it."""
        storage = self._user_storage(workspace)
        candidates: list[str] = []
        if getattr(project, "root_path", None):
            candidates.append(str(project.root_path))
        directory_name = getattr(project, "directory_name", None)
        if directory_name:
            with contextlib.suppress(OSError, ValueError):
                candidates.append(str(storage.project_root(directory_name)))
        for task in tasks:
            if task.workspace_id != workspace.id or task.project_id != project.id:
                continue
            for name in (task.source_directory, task.target_directory):
                if not name:
                    continue
                try:
                    candidates.append(str(storage.project_root(name)))
                except (OSError, ValueError):
                    continue
        for candidate in candidates:
            try:
                found = raw_entries.get(registry_key(candidate))
            except (OSError, RuntimeError):
                continue
            if found is None:
                continue
            name, raw_path = found
            if not await self.preserved_path_safe(workspace, project, raw_path):
                return "unsafe", None
            return (
                "safe",
                PreservedProjectEntry(
                    id=project.id,
                    state=project.state,
                    memory_project_name=name,
                    root_path=raw_path,
                    is_default=project.is_default,
                ),
            )
        return "none", None

    async def preserved_path_safe(
        self, workspace: Workspace, project: Project, raw_path: str
    ) -> bool:
        """An omitted entry may be kept only at its recorded path, never a replacement."""
        storage = self._user_storage(workspace)
        path = Path(raw_path)
        try:
            parent_matches = os.path.normcase(str(path.parent)) == os.path.normcase(
                str(storage.project_root_dir)
            )
        except (OSError, ValueError):
            return False
        if not parent_matches:
            return False
        try:
            is_link, exists = await asyncio.to_thread(_path_link_and_exists, path)
        except OSError:
            return False
        if is_link:
            return False
        if not exists:
            # The original directory is missing. Keeping the existing entry is
            # what preserves the upstream UUID while recovery is pending.
            return True
        evidence = None
        if self._sessions is not None:
            async with self._sessions() as session:
                evidence = await session.scalar(
                    select(ProjectOwnershipEvidence).where(
                        ProjectOwnershipEvidence.workspace_id == workspace.id,
                        ProjectOwnershipEvidence.project_id == project.id,
                    )
                )
        if evidence is None or evidence.quarantined_at is not None:
            return False
        expected = manifest_root_identity(evidence.manifest)
        actual = await asyncio.to_thread(directory_root_identity, path)
        return expected is not None and actual == expected

    async def mark_pending(self, workspace_ids: set[str]) -> None:
        """Record that a workspace still needs its registry synchronized."""
        if not workspace_ids or self._sessions is None:
            return
        async with self._sessions() as session:
            await session.execute(
                update(Workspace)
                .where(Workspace.id.in_(workspace_ids))
                .values(sync_pending=True)
            )
            await session.commit()

    async def prepare_engine(self) -> None:
        """Republish the authorized registry before any engine process starts."""
        marker = SharedEngineStorage.for_root(self._data_root).active_marker
        was_shared = await asyncio.to_thread(marker.is_file)
        shared = self._is_shared_engine()
        workspaces = await self._maintenance_workspaces()
        engine = self._engine()
        if shared:
            shared_storage = SharedEngineStorage.for_root(self._data_root)
            if not await self._config_read(None, shared_storage, True):
                settings = await engine.config.provision_workspace_database("shared")
                settings.pop("database_name", None)
                await self._config_initialize(
                    None, shared_storage, shared_storage.main_root, settings, True
                )
        else:
            for workspace in workspaces:
                user_store = self._user_storage(workspace)
                if "database_backend" not in await self._config_read(
                    workspace, user_store, False
                ):
                    settings = await engine.config.provision_workspace_database(
                        workspace.owner_id
                    )
                    settings.pop("database_name", None)
                    await self._config_update(
                        workspace, user_store, dict(settings), False
                    )
        if shared:
            published = await self._publish_all_fn(workspaces, True, True, None)
            if not published:
                raise self._registry_unavailable_error
        else:
            # Independent mode publishes one workspace at a time: each user's
            # configuration must only ever contain that user's own projects,
            # including during a mode switch back from the shared engine.
            failed = False
            for workspace in workspaces:
                if not await self._publish_workspace_fn(workspace, None):
                    failed = True
            if failed:
                # Finish independent publications but never commit a partial
                # mode switch or reset the previous bindings.
                raise self._registry_unavailable_error
        if shared != was_shared:
            if self._sessions is not None:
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

    async def publish(
        self, workspace: Workspace, *, include_project_ids: set[str] | None = None
    ) -> bool:
        """Publish one workspace's authorized projects. Failures stay retryable."""
        if not self._is_shared_engine():
            return await self._publish_all_fn(
                [workspace], False, False, include_project_ids
            )
        # The shared engine serves every owner, so its map is rebuilt from all
        # workspaces instead of dropping the other users' projects.
        return await self._publish_all_fn(
            await self._maintenance_workspaces(),
            True,
            False,
            include_project_ids,
        )

    async def publish_shared_for_startup(
        self, *, include_project_ids: set[str] | None = None
    ) -> bool:
        """Publish the authorized project map across all workspaces for shared startup."""
        return await self.publish_all(
            await self._maintenance_workspaces(),
            shared=True,
            reset=False,
            include_project_ids=include_project_ids,
        )

    async def publish_workspace_for_startup(
        self,
        workspace: Workspace,
        *,
        include_project_ids: set[str] | None = None,
    ) -> bool:
        """Publish only the target workspace's authorized project map for isolated startup."""
        return await self.publish_all(
            [workspace],
            shared=False,
            reset=False,
            include_project_ids=include_project_ids,
        )

    async def publish_all(
        self,
        workspaces: Sequence[Workspace],
        *,
        shared: bool,
        reset: bool = False,
        include_project_ids: set[str] | None = None,
    ) -> bool:
        """Publish an authorized project map, skipping unusable directories."""
        if not shared and len(workspaces) != 1:
            # One user's configuration must never receive another user's
            # projects, so an independent publication is always per workspace.
            logger.error("独立模式拒绝一次发布多个工作区的项目配置")
            return False
        storage: UserStorage | SharedEngineStorage = (
            SharedEngineStorage.for_root(self._data_root)
            if shared
            else self._user_storage(workspaces[0])
        )
        # Shared configuration failures must not mark healthy, unrelated owners
        # pending: only workspaces with a coordinated or pending relocation need
        # durable retries from this publication attempt.
        affected: set[str] = set() if shared else {workspaces[0].id}
        try:
            records = [
                (owner, item)
                for owner in workspaces
                for item in await self._all_for_workspace(owner)
            ]
            unresolved: set[str] = await self.unresolved_project_ids(
                {owner.id for owner in workspaces}
            )
            include = include_project_ids or set()
            publication_owner = None if shared or not workspaces else workspaces[0]
            disabled_agents: set[str] = set()
            if self._sessions is not None:
                async with self._sessions() as session:
                    disabled_agents = set(
                        (
                            await session.scalars(
                                select(Agent.id).where(
                                    Agent.workspace_id.in_(
                                        {owner.id for owner in workspaces}
                                    ),
                                    Agent.status != "active",
                                )
                            )
                        ).all()
                    )
            usable: list[Project] = []
            unusable: list[tuple[Workspace, Project]] = []
            coordinated = bool(include)
            pending_tasks = await self.pending_tasks({owner.id for owner in workspaces})
            affected.update(task.workspace_id for task in pending_tasks)
            if coordinated:
                owner_by_project = {item.id: owner.id for owner, item in records}
                affected.update(
                    owner_by_project[project_id]
                    for project_id in include
                    if project_id in owner_by_project
                )
            # Resolve retry owners before either registry read can fail.
            registered_keys = await self._registered_path_keys(
                publication_owner, storage, shared
            )
            raw_entries = (
                await self._registered_entries(publication_owner, storage, shared)
                if coordinated or pending_tasks
                else {}
            )
            preserved: list[PreservedProjectEntry] = []
            for owner, item in records:
                if item.state in {"active", "provisioning"}:
                    if item.id in unresolved - include:
                        # An unresolved relocation task must not expose a new
                        # directory, but an existing safe entry with an upstream
                        # UUID must be preserved so Basic Memory does not drop
                        # its original binding before recovery completes.
                        has_binding = any(
                            task.project_id == item.id and task.source_memory_project_id
                            for task in pending_tasks
                        )
                        if include or has_binding:
                            status, entry = await self.preserved_entry(
                                owner, item, raw_entries, pending_tasks
                            )
                            if status == "safe" and entry is not None:
                                preserved.append(entry)
                                unusable.append((owner, item))
                                continue
                            if status == "unsafe":
                                logger.error(
                                    "项目 %s 的原登记路径存在替换目录，拒绝改动引擎配置",
                                    item.id,
                                )
                                await self._mark_pending_fn({owner.id})
                                return False
                        logger.warning(
                            "项目 %s 存在未决迁移任务，暂不登记到引擎", item.id
                        )
                        unusable.append((owner, item))
                        continue
                    try:
                        await self._project_root(owner, item)
                    except self._recoverable_root_errors as error:
                        disabled_agent = (
                            getattr(item, "owner_agent_id", None) in disabled_agents
                        )
                        bound = (
                            bool(getattr(item, "memory_project_id", None))
                            or (
                                bool(item.root_path)
                                and registry_key(item.root_path) in registered_keys
                            )
                        ) and not disabled_agent
                        if bound:
                            if coordinated:
                                status, entry = await self.preserved_entry(
                                    owner, item, raw_entries, pending_tasks
                                )
                                if status == "safe" and entry is not None:
                                    preserved.append(entry)
                                    unusable.append((owner, item))
                                    continue
                            logger.error(
                                "项目 %s 的已绑定目录不可用，拒绝改动引擎配置：%s",
                                item.id,
                                error,
                            )
                            await self._mark_pending_fn({owner.id})
                            return False
                        logger.warning(
                            "项目 %s 的目录不可用，暂不登记到引擎：%s", item.id, error
                        )
                        unusable.append((owner, item))
                        continue
                usable.append(item)
            scope = self._scope_for(publication_owner, storage, shared)
            entries: list[Project | PreservedProjectEntry] = [*usable, *preserved]
            specs = [
                ProjectRegistrationSpec(
                    project_id=str(item.id),
                    engine_key=(
                        shared_name(str(item.id))
                        if shared
                        else item.memory_project_name
                    ),
                    root_path=Path(item.root_path),
                    is_default=bool(item.is_default),
                    state=item.state,
                )
                for item in entries
            ]
            try:
                await self._engine().registry.publish_projects(
                    scope, specs, reset=reset
                )
            except (OSError, ValueError, EngineError):
                return False
            if unusable:
                # The remaining projects stay usable, but the durable flag keeps
                # the workspace retryable instead of looking fully synchronized.
                await self._mark_pending_fn({owner.id for owner, _ in unusable})
        except (OSError, ValueError, EngineError):
            await self._mark_pending_fn(affected)
            return False
        return True
