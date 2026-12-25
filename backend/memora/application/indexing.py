"""Single-instance workspace index maintenance and durable task snapshots."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from memora.application.projects import ProjectService
from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineDeploymentMode,
    EngineEmbeddingDimensionError,
    EngineEmbeddingError,
    EngineError,
    EngineScope,
    EngineSettingsInvalidError,
    EngineUnavailableError,
)
from memora.infrastructure.db.models import Workspace
from memora.infrastructure.index_jobs import IndexJob, _last, _save
from memora.infrastructure.notes import local_views
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
)
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    shared_name,
    workspace_storage,
)

ScopeStorage = UserStorage | SharedEngineStorage

IndexScope = Workspace | SharedEngine


class IndexBusy(Exception):
    pass


class InvalidSettings(ValueError):
    pass


def _probe_dict(probe: EmbeddingProbeConfig) -> dict[str, object]:
    return {
        "provider": probe.provider,
        "model": probe.model,
        "api_key": probe.api_key,
        "api_base": probe.api_base,
        "dimensions": probe.dimensions,
    }


class _EmbeddingBridge:
    """Invoke the engine indexing port with legacy storage-facing signatures."""

    def __init__(self, engine, root: Path) -> None:
        self._engine = engine
        self._root = root

    def _scope(self, storage: object) -> EngineScope:
        if isinstance(storage, SharedEngineStorage):
            return self._engine.shared_scope()
        owner = getattr(storage, "owner_id", None)
        return EngineScope(
            scope_id=str(owner),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(owner) if owner is not None else None,
            workspace_data_dir=str(getattr(storage, "home", "")),
        )

    async def check(self, storage: object, settings: dict[str, object]) -> None:
        dimensions = settings.get("dimensions")
        probe = EmbeddingProbeConfig(
            provider=str(settings.get("provider", "fastembed")),
            model=str(settings.get("model", "BAAI/bge-small-en-v1.5")),
            api_key=(
                settings.get("api_key")
                if isinstance(settings.get("api_key"), str)
                else None
            ),
            api_base=(
                settings.get("api_base")
                if isinstance(settings.get("api_base"), str)
                else None
            ),
            dimensions=(
                dimensions
                if isinstance(dimensions, int) and not isinstance(dimensions, bool)
                else None
            ),
        )
        await self._engine.indexing.check_embedding(self._scope(storage), probe)

    async def rebuild(self, storage: object, project: str, full: bool) -> None:
        await self._engine.indexing.reindex_project(
            self._scope(storage), project, full=full
        )


class IndexService:
    def __init__(
        self, root: Path, projects: ProjectService, engine: object | None = None
    ) -> None:
        self.root = root
        self.projects = projects
        self._engine = engine
        self.embedding = _EmbeddingBridge(self.engine, root)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.unsaved: dict[str, IndexJob] = {}
        self.registry = asyncio.create_task(self._retry_registry())

    @property
    def engine(self):
        if getattr(self, "_engine", None) is None:
            candidate = getattr(self.projects, "engine", None)
            if candidate is not None:
                self._engine = candidate
            else:
                from memora.infrastructure.engines.factory import default_engine

                self._engine = default_engine(self.root)
        return self._engine

    def _scope(self, workspace: IndexScope) -> EngineScope:
        if isinstance(workspace, SharedEngine) or shared_engine():
            return self.engine.shared_scope()
        return EngineScope(
            scope_id=str(workspace.id),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(getattr(workspace, "owner_id", "")) or None,
            workspace_data_dir=str(getattr(workspace, "data_dir", "")),
        )

    def storage(self, workspace: IndexScope) -> ScopeStorage:
        return workspace_storage(self.root, workspace)

    async def _config_read(
        self, workspace: IndexScope, storage: object
    ) -> dict[str, object]:
        return await self.engine.config.read_raw_config(self._scope(workspace))

    async def _config_update(
        self,
        workspace: IndexScope,
        storage: object,
        changes: dict[str, object],
        remove: tuple[str, ...],
    ) -> dict[str, object]:
        return await self.engine.config.update_settings(
            self._scope(workspace), changes, remove_keys=remove
        )

    async def _retry_registry_once(self) -> None:
        if shared_engine():
            storage = SharedEngineStorage.for_root(self.root)
            scope = self.engine.shared_scope()
            if not self.engine.runtime.is_running(
                scope
            ) and not self.engine.runtime.is_index_claimed(scope):
                async with self.projects.coordinate():
                    if (
                        not self.engine.runtime.is_running(scope)
                        and not self.engine.runtime.is_index_claimed(scope)
                        and not await self.projects.has_pending_relocation_bindings(
                            storage
                        )
                    ):
                        await self.engine.runtime.ensure_ready(scope)
        await self.projects.reconcile_ownership_evidence()
        await self.projects.finalize_pending_checkpoints()
        await self.projects.sync_active()

    async def _retry_registry(self) -> None:
        while True:
            await asyncio.sleep(5)
            try:
                await self._retry_registry_once()
            except (SQLAlchemyError, OSError, ValueError, EngineError):
                await asyncio.sleep(25)

    async def close(self) -> None:
        tasks = [self.registry, *self.tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def lock(self, workspace: IndexScope) -> asyncio.Lock:
        return self.locks.setdefault(workspace.id, asyncio.Lock())

    def busy(self, workspace: IndexScope) -> bool:
        return workspace.id in self.tasks

    async def current(self, workspace: IndexScope) -> IndexJob | None:
        async with self.lock(workspace):
            storage = self.storage(workspace)
            if workspace.id in self.unsaved:
                return self.unsaved[workspace.id]
            return await asyncio.to_thread(
                _last, storage.snapshot_file, storage.data_root, self.busy(workspace)
            )

    async def test(
        self, workspace: IndexScope, changes: dict[str, object], remove: tuple[str, ...]
    ) -> None:
        storage = self.storage(workspace)
        scope = self._scope(workspace)
        if not self.engine.runtime.claim_index(scope):
            raise IndexBusy
        try:
            config = await self._config_read(workspace, storage)
            try:
                probe = self.engine.config.resolve_embedding_probe(
                    config, changes, remove
                )
            except EngineSettingsInvalidError as error:
                raise InvalidSettings(str(error)) from error
            await self.embedding.check(storage, _probe_dict(probe))
        finally:
            self.engine.runtime.release_index(scope)

    async def save_settings(
        self,
        workspace: IndexScope,
        changes: dict[str, object],
        remove: tuple[str, ...],
        rebuild: bool,
    ) -> IndexJob | None:
        async with (
            (
                self.projects.coordinate()
                if isinstance(workspace, SharedEngine)
                else nullcontext()
            ),
            self.projects.lock(workspace),
            self.lock(workspace),
        ):
            return await self._save_settings_locked(workspace, changes, remove, rebuild)

    async def _save_settings_locked(
        self,
        workspace: IndexScope,
        changes: dict[str, object],
        remove: tuple[str, ...],
        rebuild: bool,
    ) -> IndexJob | None:
        storage = self.storage(workspace)
        scope = self._scope(workspace)
        if self.busy(workspace) or self.engine.runtime.is_index_claimed(scope):
            raise IndexBusy
        config = await self._config_read(workspace, storage)
        if (
            config.get("reranker_api_key")
            and "reranker_api_base" in changes
            and changes["reranker_api_base"] != config.get("reranker_api_base")
            and "reranker_api_key" not in changes
            and "reranker_api_key" not in remove
        ):
            raise InvalidSettings("服务地址已变更，请重新填写或清除密钥")
        if "semantic_embedding_model" in changes:
            try:
                self.engine.config.resolve_embedding_probe(config, changes, remove)
            except EngineSettingsInvalidError as error:
                raise InvalidSettings(str(error)) from error
            if rebuild:
                return await self.start_locked(workspace, True, changes, remove)
            if await self.engine.config.requires_vector_rebuild(scope, config, changes):
                raise IndexBusy("请确认验证并重建工作区向量")
        await self._config_update(workspace, storage, changes, remove)
        return None

    async def submit(self, workspace: IndexScope, full: bool) -> IndexJob:
        async with self.lock(workspace):
            return await self.start_locked(workspace, full)

    async def restart(self, scope: SharedEngine) -> IndexJob:
        async with self.lock(scope):
            return await self.start_locked(scope, False, restart=True)

    async def start_locked(
        self,
        workspace: IndexScope,
        full: bool,
        changes: dict[str, object] | None = None,
        remove: tuple[str, ...] = (),
        *,
        restart: bool = False,
    ) -> IndexJob:
        storage = self.storage(workspace)
        scope = self._scope(workspace)
        if self.busy(workspace) or not self.engine.runtime.claim_index(scope):
            raise IndexBusy

        def finished(_: asyncio.Task[None]) -> None:
            self.tasks.pop(workspace.id, None)
            self.engine.runtime.release_index(scope)

        try:
            job = IndexJob(
                full=full,
                operation="restart" if restart else "index",
                stage="restart" if restart else "check",
            )
            await asyncio.to_thread(
                _save, storage.snapshot_file, job, storage.data_root
            )
            self.unsaved.pop(workspace.id, None)
            task = asyncio.create_task(
                self._run(workspace, job.model_copy(), changes, remove)
            )
            self.tasks[workspace.id] = task
            task.add_done_callback(finished)
            return job
        finally:
            if not self.busy(workspace):
                self.engine.runtime.release_index(scope)

    async def _run(
        self,
        workspace: IndexScope,
        job: IndexJob,
        changes: dict[str, object] | None,
        remove: tuple[str, ...],
    ) -> None:
        storage = self.storage(workspace)
        scope = self._scope(workspace)
        restore = False
        try:
            async with (
                self.projects.coordinate()
                if isinstance(workspace, SharedEngine)
                else nullcontext()
            ):
                if job.operation == "restart":
                    async with asyncio.timeout(120):
                        if not await self.engine.runtime.is_installed():
                            raise EngineUnavailableError(
                                "Basic Memory runtime is unavailable"
                            )
                        async with self.engine.runtime.maintenance_session(scope):
                            pass
                        status = await self.engine.runtime.ensure_ready(scope)
                        if not status.running:
                            raise RuntimeError("Restart failed")
                    job.status = "succeeded"
                    return
                config = await self._config_read(workspace, storage)
                try:
                    probe = self.engine.config.resolve_embedding_probe(
                        config, changes or {}, remove
                    )
                except EngineSettingsInvalidError as error:
                    raise InvalidSettings(str(error)) from error
                await self.embedding.check(storage, _probe_dict(probe))
                if changes:
                    job.stage = "configure"
                    await asyncio.to_thread(
                        _save, storage.snapshot_file, job, storage.data_root
                    )
                    async with self.projects.lock(workspace):
                        restore = self.engine.runtime.is_running(scope)
                        async with self.engine.runtime.maintenance_session(scope):
                            await self._config_update(
                                workspace, storage, changes, remove
                            )
                            job.settings_applied = True
                job.stage = "registry"
                await asyncio.to_thread(
                    _save, storage.snapshot_file, job, storage.data_root
                )
                shared = isinstance(workspace, SharedEngine)
                tenants = (
                    await self.projects.maintenance_workspaces()
                    if shared
                    else [workspace]
                )
                batches = []
                for tenant in tenants:
                    if not await self.projects.synchronize(tenant):
                        raise RuntimeError("Registry unavailable")
                    projects = await self.projects.list_active(tenant)
                    batches.append((tenant, projects))
                    job.total += len(projects)
                restore = True
                tenant_locks = [
                    self.projects.lock(tenant)
                    for tenant in sorted(tenants, key=lambda item: item.id)
                ]
                for tenant_lock in tenant_locks:
                    await tenant_lock.acquire()
                try:
                    async with self.engine.runtime.maintenance_session(scope):
                        for tenant, projects in batches:
                            if shared and {
                                p.id for p in await self.projects.list_active(tenant)
                            } != {p.id for p in projects}:
                                raise RuntimeError("Projects changed")
                            for project in projects:
                                root = await self.projects.project_root(tenant, project)
                                external = await self.projects.resolve_memory_id(
                                    tenant, project
                                )
                                for delay in (0.1, 0.3, 1.0):
                                    if external is not None:
                                        break
                                    await asyncio.sleep(delay)
                                    external = await self.projects.resolve_memory_id(
                                        tenant, project
                                    )
                                if (
                                    not external
                                    or project.memory_project_id != external
                                ):
                                    raise RuntimeError("Unconfirmed project")
                                job.stage = "index"
                                await asyncio.to_thread(
                                    _save, storage.snapshot_file, job, storage.data_root
                                )
                                await self.embedding.rebuild(
                                    storage,
                                    shared_name(project.id)
                                    if shared
                                    else project.memory_project_name,
                                    job.full,
                                )
                                job.stage = "verify"
                                await asyncio.to_thread(
                                    _save, storage.snapshot_file, job, storage.data_root
                                )
                                local = await local_views.local_summary_async(
                                    root, include_previews=False, scan_notes=True
                                )
                                vectors = (
                                    await self.engine.indexing.vector_stats(
                                        self._scope(tenant),
                                        project.memory_project_id,
                                    )
                                ).to_dict()
                                if not vectors["available"]:
                                    raise RuntimeError("Unconfirmed project")
                                if vectors["pending"] or (
                                    local["notes"] and not vectors["total"]
                                ):
                                    raise RuntimeError("Incomplete index")
                                job.completed += 1
                finally:
                    for tenant_lock in reversed(tenant_locks):
                        tenant_lock.release()
                job.stage = "restart"
                await asyncio.to_thread(
                    _save, storage.snapshot_file, job, storage.data_root
                )
                status = await self.engine.runtime.ensure_ready(scope)
                if not status.running:
                    raise RuntimeError("Restart failed")
                job.status = "succeeded"
        except asyncio.CancelledError:
            job.status = "interrupted"
            raise
        except Exception as exc:  # noqa: BLE001 - terminal boundary of the detached job
            job.status = "failed"
            if isinstance(exc, EngineEmbeddingDimensionError):
                job.error = "dimension_mismatch"
            elif isinstance(exc, TimeoutError):
                job.error = "timeout"
            elif isinstance(exc, EngineUnavailableError):
                job.error = "runtime_missing"
            elif isinstance(exc, EngineEmbeddingError):
                job.error = job.stage + "_failed"
            elif isinstance(exc, OSError):
                job.error = "storage"
            else:
                job.error = job.stage + "_failed"
            if restore and not self.engine.runtime.is_running(scope):
                try:
                    status = await asyncio.wait_for(
                        self.engine.runtime.ensure_ready(scope), 60
                    )
                    job.recovery_failed = not status.running
                except (TimeoutError, OSError, RuntimeError):
                    job.recovery_failed = True
        finally:
            job.finished_at = datetime.now(UTC)
            try:
                await asyncio.to_thread(
                    _save, storage.snapshot_file, job, storage.data_root
                )
            except OSError:
                job.status = "failed"
                job.error = "storage"
                self.unsaved[workspace.id] = job
