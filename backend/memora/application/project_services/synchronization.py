"""Project registry verification, synchronization, and active workspace retries."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.application.project_services import (
    RECOVERABLE_RENAME_STAGES,
    registry_key,
)
from memora.domain.engine import EngineError
from memora.infrastructure.db.models import (
    Project,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
)

CoordinateFn = Callable[[], AbstractAsyncContextManager[None]]
WorkspaceLockFn = Callable[[str], asyncio.Lock]
ProjectGateFn = Callable[[str], AbstractAsyncContextManager[None]]
SharedModeFn = Callable[[], bool]
StorageForWorkspaceFn = Callable[[Workspace], UserStorage | SharedEngineStorage]
UserStorageFn = Callable[[Workspace], UserStorage]
AllForWorkspaceFn = Callable[[Workspace], Awaitable[list[Project]]]
ProjectRootFn = Callable[[Workspace, Project], Awaitable[Path]]
ResolveMemoryIdFn = Callable[[Workspace, Project], Awaitable[str | None]]
RuntimeActiveFn = Callable[[Workspace, object], bool]
EnsureRuntimeFn = Callable[[Workspace, object], Awaitable[dict[str, object]]]
SyncUpstreamFn = Callable[[Workspace], Awaitable[None]]
RegistryRowsFn = Callable[
    [object, object, bool], Awaitable[list[tuple[int, str, str]] | None]
]
RegisteredEntriesFn = Callable[
    [object, object, bool], Awaitable[dict[str, tuple[str, str]]]
]
ProjectIdSetQueryFn = Callable[[set[str]], Awaitable[set[str]]]
PendingTasksQueryFn = Callable[[set[str]], Awaitable[list[ProjectRenameTask]]]
PublishWorkspaceFn = Callable[[Workspace, set[str] | None], Awaitable[bool]]
EngineStartSafeFn = Callable[[object, Workspace | None, bool], Awaitable[bool]]
MarkPendingFn = Callable[[set[str]], Awaitable[None]]
MoveIntactFn = Callable[[Workspace, ProjectRenameTask], Awaitable[bool]]
BlockMoveFn = Callable[[Workspace, str], Awaitable[None]]
UpdateBindingFn = Callable[[Workspace, ProjectRenameTask, object], Awaitable[None]]
FinishCommittedTaskFn = Callable[[Workspace, ProjectRenameTask], Awaitable[bool]]
RecoverTaskLockedFn = Callable[[Workspace, str], Awaitable[None]]
SynchronizeFn = Callable[[Workspace], Awaitable[bool]]
SynchronizeLockedFn = Callable[[Workspace, ProjectRenameTask | None], Awaitable[bool]]


class ProjectSynchronizationService:
    """Verify upstream registry mappings and coordinate workspace synchronization."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None,
        coordinate: CoordinateFn,
        workspace_lock: WorkspaceLockFn,
        project_gate: ProjectGateFn,
        is_shared_engine: SharedModeFn,
        storage_for_workspace: StorageForWorkspaceFn,
        user_storage: UserStorageFn,
        all_for_workspace: AllForWorkspaceFn,
        project_root: ProjectRootFn,
        resolve_memory_id: ResolveMemoryIdFn,
        is_runtime_active: RuntimeActiveFn,
        ensure_runtime: EnsureRuntimeFn,
        sync_upstream: SyncUpstreamFn,
        registry_rows: RegistryRowsFn,
        registered_entries: RegisteredEntriesFn,
        unresolved_project_ids: ProjectIdSetQueryFn,
        recoverable_unresolved_project_ids: ProjectIdSetQueryFn,
        pending_tasks: PendingTasksQueryFn,
        publish_workspace: PublishWorkspaceFn,
        engine_start_safe: EngineStartSafeFn,
        mark_pending: MarkPendingFn,
        move_intact: MoveIntactFn,
        block_move: BlockMoveFn,
        update_binding: UpdateBindingFn,
        finish_committed_task: FinishCommittedTaskFn,
        recover_task_locked: RecoverTaskLockedFn,
        registry_unavailable_error: type[Exception],
        missing_error: type[Exception],
        path_violation_error: type[Exception],
        quarantined_error: type[Exception],
        rename_blocked_error: type[Exception],
        synchronize_hook: SynchronizeFn | None = None,
        synchronize_locked_hook: SynchronizeLockedFn | None = None,
    ) -> None:
        self._sessions = session_factory
        self._coordinate = coordinate
        self._workspace_lock = workspace_lock
        self._project_gate = project_gate
        self._is_shared_engine = is_shared_engine
        self._storage_for_workspace = storage_for_workspace
        self._user_storage = user_storage
        self._all_for_workspace = all_for_workspace
        self._project_root = project_root
        self._resolve_memory_id = resolve_memory_id
        self._is_runtime_active = is_runtime_active
        self._ensure_runtime = ensure_runtime
        self._sync_upstream = sync_upstream
        self._registry_rows = registry_rows
        self._registered_entries = registered_entries
        self._unresolved_project_ids = unresolved_project_ids
        self._recoverable_unresolved_project_ids = recoverable_unresolved_project_ids
        self._pending_tasks = pending_tasks
        self._publish_workspace = publish_workspace
        self._engine_start_safe = engine_start_safe
        self._mark_pending = mark_pending
        self._move_intact = move_intact
        self._block_move = block_move
        self._update_binding = update_binding
        self._finish_committed_task = finish_committed_task
        self._recover_task_locked = recover_task_locked
        self._registry_unavailable_error = registry_unavailable_error
        self._missing_error = missing_error
        self._path_violation_error = path_violation_error
        self._quarantined_error = quarantined_error
        self._rename_blocked_error = rename_blocked_error
        self._missing_or_violation_errors: tuple[type[BaseException], ...] = (
            missing_error,
            path_violation_error,
        )
        self._sync_active_recoverable_errors: tuple[type[BaseException], ...] = (
            registry_unavailable_error,
            path_violation_error,
            missing_error,
            OSError,
            SQLAlchemyError,
        )
        self._synchronize_fn: SynchronizeFn = synchronize_hook or self.synchronize
        self._synchronize_locked_fn: SynchronizeLockedFn = (
            synchronize_locked_hook or self._default_synchronize_locked
        )

    async def _default_synchronize_locked(
        self,
        workspace: Workspace,
        relocation: ProjectRenameTask | None = None,
    ) -> bool:
        return await self.synchronize_locked(workspace, relocation=relocation)

    async def require_usable(
        self, workspace: Workspace, *, skip: set[str] | None = None
    ) -> None:
        """Refuse a synchronization that cannot succeed yet."""
        for item in await self._all_for_workspace(workspace):
            if item.state in {"active", "provisioning"} and (
                not skip or item.id not in skip
            ):
                try:
                    await self._project_root(workspace, item)
                except self._quarantined_error as error:
                    await self._mark_pending({workspace.id})
                    raise self._quarantined_error from error
                except self._missing_or_violation_errors as error:
                    await self._mark_pending({workspace.id})
                    raise self._missing_error from error

    async def verify_registry(
        self,
        workspace_or_storage: object,
        storage_or_resolved: object = None,
        resolved: dict[str, str] | None = None,
        *,
        deferred: dict[str, str] | None = None,
        shared: bool = False,
    ) -> None:
        """The engine registry must match the published projects exactly."""
        if resolved is None:
            workspace: object = None
            storage: object = workspace_or_storage
            resolved_map: dict[str, str] = (
                {str(k): str(v) for k, v in storage_or_resolved.items()}
                if isinstance(storage_or_resolved, dict)
                else {}
            )
        else:
            workspace = workspace_or_storage
            storage = storage_or_resolved
            resolved_map = resolved
        rows = await self._registry_rows(workspace, storage, shared)
        if rows is None:
            raise self._registry_unavailable_error
        try:
            published: set[str] = set(
                await self._registered_entries(workspace, storage, shared)
            )
        except (EngineError, OSError, ValueError) as error:
            raise self._registry_unavailable_error from error
        deferred_map = deferred or {}
        # The shared engine's own empty main is published without a platform
        # project, so it may be registered but is never required. Nothing else
        # outside the platform's own publication may appear.
        allowed = set(published) | set(deferred_map)
        seen: dict[str, str] = {}
        internals: set[int] = set()
        externals: set[str] = set()
        for internal, external, raw in rows:
            if not isinstance(raw, str) or type(internal) is not int or internal <= 0:
                raise self._registry_unavailable_error
            key = registry_key(raw)
            external_text = str(external)
            if (
                key not in allowed
                or (key not in published and deferred_map.get(key) != external_text)
                or key in seen
                or internal in internals
                or external_text in externals
            ):
                # Root, internal ID and external ID must all be unique: a
                # duplicated identity would route a request to another project.
                raise self._registry_unavailable_error
            seen[key] = external_text
            internals.add(internal)
            externals.add(external_text)
        # Every authorized project must be registered exactly once, and the
        # engine must not hold a row for a path the platform never published.
        if not set(resolved_map).issubset(seen):
            raise self._registry_unavailable_error
        if not set(seen).issubset(allowed):
            raise self._registry_unavailable_error
        for key, external in resolved_map.items():
            if seen.get(key) != external:
                raise self._registry_unavailable_error

    async def pending_bindings(self, workspace: Workspace) -> list[ProjectRenameTask]:
        """Still-recoverable relocation tasks that may remove or reset bindings."""
        if self._sessions is None:
            return []
        query = (
            select(ProjectRenameTask)
            .where(ProjectRenameTask.stage.in_(RECOVERABLE_RENAME_STAGES))
            .order_by(ProjectRenameTask.created_at, ProjectRenameTask.id)
        )
        if not self._is_shared_engine():
            query = query.where(ProjectRenameTask.workspace_id == workspace.id)
        async with self._sessions() as session:
            return list(await session.scalars(query))

    async def synchronize(self, workspace: Workspace) -> bool:
        async with self._coordinate(), self._workspace_lock(workspace.id):
            pending = await self.pending_bindings(workspace)
            tasks = [task for task in pending if task.workspace_id == workspace.id]
            if not tasks:
                # Another owner's unfinished recovery is preserved through the
                # coordinated publication whenever this workspace has its own
                # task to finish. A bare general sync has no such include set, so
                # it must not rewrite the shared map while someone else is
                # mid-recovery -- defer just this pass instead of blocking their
                # task. Without another task the workspace syncs normally.
                if self._is_shared_engine() and any(
                    task.workspace_id != workspace.id for task in pending
                ):
                    return False
                return await self._synchronize_locked_fn(workspace, None)
            completed = True
            for task in sorted(
                tasks, key=lambda item: (item.project_id, item.created_at, item.id)
            ):
                # Retry every project independently under its own gate so one
                # blocked task never hides another project's recovery.
                async with self._project_gate(task.project_id):
                    try:
                        if task.stage == "committed":
                            if not await self._finish_committed_task(workspace, task):
                                completed = False
                        else:
                            await self._recover_task_locked(workspace, task.id)
                    except self._rename_blocked_error:
                        completed = False
            return completed and not await self._recoverable_unresolved_project_ids(
                {workspace.id}
            )

    async def synchronize_locked(
        self, workspace: Workspace, *, relocation: ProjectRenameTask | None = None
    ) -> bool:
        pending = await self._unresolved_project_ids({workspace.id})
        include = {relocation.project_id} if relocation else set()
        skip = pending - include
        # Only recoverable unresolved work keeps the workspace "unsynced". A
        # blocked project is skipped for publication/isolation (``skip``) but is a
        # terminal state that never clears on its own, so it must not leave the
        # workspace pending forever or make this pass report failure.
        still_pending = (
            await self._recoverable_unresolved_project_ids({workspace.id}) - include
        )
        if relocation:
            # A missing directory for another project must not block independent
            # recovery. Quarantine and path violations still refuse publication.
            for item in await self._all_for_workspace(workspace):
                if (
                    item.state not in {"active", "provisioning"}
                    or item.id in include
                    or item.id in skip
                ):
                    continue
                try:
                    await self._project_root(workspace, item)
                except self._quarantined_error:
                    continue
                except self._missing_error:
                    skip.add(item.id)
                except self._path_violation_error:
                    continue
        await self.require_usable(workspace, skip=skip)
        if not await self._publish_workspace(workspace, include):
            raise self._registry_unavailable_error
        storage = self._storage_for_workspace(workspace)
        shared = self._is_shared_engine()
        if not await self._engine_start_safe(storage, workspace, shared):
            # A registered directory is missing; starting the engine would make
            # Basic Memory recreate it. Stay pending for offline recovery.
            await self._mark_pending({workspace.id})
            return False
        runtime = await self._ensure_runtime(workspace, storage)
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
            await self._sync_upstream(workspace)
            records = await self._all_for_workspace(workspace)
            ids: dict[str, str] = {}
            resolved: dict[str, str] = {}
            for item in records:
                if item.id in skip:
                    continue
                if item.state in {"active", "provisioning"}:
                    external = await self._resolve_memory_id(workspace, item)
                    if not external or external in ids.values():
                        raise self._registry_unavailable_error
                    if (
                        relocation
                        and item.id == relocation.project_id
                        and relocation.source_memory_project_id
                        and external != relocation.source_memory_project_id
                    ):
                        raise self._registry_unavailable_error
                    ids[item.id] = external
                    root = await self._project_root(workspace, item)
                    resolved[registry_key(str(root))] = external
            deferred: dict[str, str] = {}
            if skip:
                for pending_task in await self._pending_tasks({workspace.id}):
                    if (
                        pending_task.project_id not in skip
                        or not pending_task.source_memory_project_id
                        or not pending_task.source_directory
                    ):
                        continue
                    try:
                        source = self._user_storage(workspace).project_root(
                            pending_task.source_directory
                        )
                        key = registry_key(str(source))
                    except (OSError, RuntimeError, ValueError):
                        continue
                    deferred[key] = str(pending_task.source_memory_project_id)
            await self.verify_registry(
                workspace,
                storage,
                resolved,
                deferred=deferred,
                shared=shared,
            )
        except self._quarantined_error as error:
            await self._mark_pending({workspace.id})
            raise self._quarantined_error from error
        except self._missing_or_violation_errors as error:
            # A vanished or escaping directory keeps the workspace pending
            # with an explicit, retryable error instead of a generic failure.
            await self._mark_pending({workspace.id})
            raise self._missing_error from error
        except (OSError, ValueError) as error:
            raise self._registry_unavailable_error from error
        if self._sessions is not None:
            async with self._sessions() as session:
                for item in records:
                    if item.id in skip:
                        # Another project's unresolved binding is preserved intact,
                        # including its original upstream UUID.
                        continue
                    if item.id in ids:
                        await session.execute(
                            update(Project)
                            .where(
                                Project.workspace_id == workspace.id,
                                Project.id == item.id,
                            )
                            .values(state="active", memory_project_id=ids[item.id])
                        )
                    else:
                        await session.execute(
                            update(Project)
                            .where(
                                Project.workspace_id == workspace.id,
                                Project.id == item.id,
                            )
                            .values(
                                state="deleted",
                                is_default=False,
                                memory_project_id=None,
                            )
                        )
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == workspace.id)
                    .values(sync_pending=bool(still_pending))
                )
                await session.commit()
        return bool(include) or not still_pending

    async def sync_active(self) -> None:
        """Retry durable registry changes only for already started workspaces."""
        if self._sessions is None:
            return
        async with self._sessions() as session:
            pending = list(
                await session.scalars(
                    select(Workspace).where(Workspace.sync_pending.is_(True))
                )
            )
        for workspace in pending:
            if (
                self._is_runtime_active(
                    workspace, self._storage_for_workspace(workspace)
                )
                and not self._workspace_lock(workspace.id).locked()
            ):
                try:
                    await self._synchronize_fn(workspace)
                except self._sync_active_recoverable_errors:
                    # The durable flag remains set for the next pass. A missing
                    # or escaping directory must never stop the background loop.
                    continue
