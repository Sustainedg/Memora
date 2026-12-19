"""Single-instance workspace index maintenance and durable task snapshots."""

import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from basic_memory_platform import manager
from basic_memory_platform.application.embedding import (
    DimensionMismatch,
    EmbeddingRuntimeUnavailable,
    EmbeddingService,
)
from basic_memory_platform.application.projects import ProjectService
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import Workspace
from basic_memory_platform.infrastructure.index_jobs import IndexJob, _last, _save
from basic_memory_platform.infrastructure.notes.views import workspace_summary
from basic_memory_platform.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    shared_name,
)

IndexScope = Workspace | SharedEngine


class IndexBusy(Exception):
    pass


class InvalidSettings(ValueError):
    pass


def _candidate(
    config: dict[str, object], changes: dict[str, object], remove: tuple[str, ...]
) -> dict[str, object]:
    merged = config | changes
    for key in remove:
        merged.pop(key, None)
    if (
        merged.get("semantic_embedding_api_key")
        and "semantic_embedding_api_key" not in changes
        and merged.get("semantic_embedding_api_base")
        != config.get("semantic_embedding_api_base")
    ):
        raise InvalidSettings("服务地址已变更，请重新填写或清除密钥")
    return {
        "provider": merged.get("semantic_embedding_provider", "fastembed"),
        "model": merged.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5"),
        **{
            key: merged.get("semantic_embedding_" + key)
            for key in ("api_key", "api_base", "dimensions")
        },
    }


class IndexService:
    def __init__(self, root: Path, projects: ProjectService) -> None:
        self.root = root
        self.projects = projects
        self.embedding = EmbeddingService(root)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.unsaved: dict[str, IndexJob] = {}
        self.registry = asyncio.create_task(self._retry_registry())

    async def _retry_registry(self) -> None:
        while True:
            await asyncio.sleep(5)
            try:
                if shared_engine():
                    home = self.root / "shared-engine"
                    if not manager.runtime_active(home) and not manager.index_claimed(
                        home
                    ):
                        await manager.ensure_api_server(home, self.root)
                await self.projects.sync_active()
            except (SQLAlchemyError, OSError, ValueError):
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
            home = Path(workspace.data_dir)
            if workspace.id in self.unsaved:
                return self.unsaved[workspace.id]
            return await asyncio.to_thread(_last, home, self.busy(workspace))

    async def test(
        self, workspace: IndexScope, changes: dict[str, object], remove: tuple[str, ...]
    ) -> None:
        home = Path(workspace.data_dir)
        if not manager.claim_index(home):
            raise IndexBusy
        try:
            await self.embedding.check(
                home, _candidate(await workspace_configs.read(home), changes, remove)
            )
        finally:
            manager.release_index(home)

    async def save_settings(
        self,
        workspace: IndexScope,
        changes: dict[str, object],
        remove: tuple[str, ...],
        rebuild: bool,
    ) -> IndexJob | None:
        home = Path(workspace.data_dir)
        async with self.lock(workspace):
            if self.busy(workspace) or manager.index_claimed(home):
                raise IndexBusy
            config = await workspace_configs.read(home)
            if (
                config.get("reranker_api_key")
                and "reranker_api_base" in changes
                and changes["reranker_api_base"] != config.get("reranker_api_base")
                and "reranker_api_key" not in changes
                and "reranker_api_key" not in remove
            ):
                raise InvalidSettings("服务地址已变更，请重新填写或清除密钥")
            if "semantic_embedding_model" in changes:
                _candidate(config, changes, remove)
                if rebuild:
                    return await self.start_locked(workspace, True, changes, remove)
                if (
                    isinstance(workspace, SharedEngine)
                    or config.get("database_backend") == "postgres"
                    or await asyncio.to_thread((home / "config" / "memory.db").exists)
                ):
                    raise IndexBusy("请确认验证并重建工作区向量")
            async with (
                (
                    self.projects.coordinate()
                    if isinstance(workspace, SharedEngine)
                    else nullcontext()
                ),
                self.projects.lock(workspace),
            ):
                await workspace_configs.update(home, changes, remove_keys=remove)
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
        home = Path(workspace.data_dir)
        if self.busy(workspace) or not manager.claim_index(home):
            raise IndexBusy

        def finished(_: asyncio.Task[None]) -> None:
            self.tasks.pop(workspace.id, None)
            manager.release_index(home)

        try:
            job = IndexJob(
                full=full,
                operation="restart" if restart else "index",
                stage="restart" if restart else "check",
            )
            await asyncio.to_thread(_save, home, job)
            self.unsaved.pop(workspace.id, None)
            task = asyncio.create_task(
                self._run(workspace, job.model_copy(), changes, remove)
            )
            self.tasks[workspace.id] = task
            task.add_done_callback(finished)
            return job
        finally:
            if not self.busy(workspace):
                manager.release_index(home)

    async def _run(
        self,
        workspace: IndexScope,
        job: IndexJob,
        changes: dict[str, object] | None,
        remove: tuple[str, ...],
    ) -> None:
        home = Path(workspace.data_dir)
        restore = False
        try:
            async with (
                self.projects.coordinate()
                if isinstance(workspace, SharedEngine)
                else nullcontext()
            ):
                if job.operation == "restart":
                    if not await asyncio.to_thread(
                        manager.runtime_python(self.root).is_file
                    ):
                        raise EmbeddingRuntimeUnavailable
                    async with asyncio.timeout(120):
                        async with manager.index_maintenance(home):
                            pass
                        if not (await manager.ensure_api_server(home, self.root)).get(
                            "running"
                        ):
                            raise RuntimeError("Restart failed")
                    job.status = "succeeded"
                    return
                config = await workspace_configs.read(home)
                await self.embedding.check(
                    home, _candidate(config, changes or {}, remove)
                )
                if changes:
                    job.stage = "configure"
                    await asyncio.to_thread(_save, home, job)
                    async with self.projects.lock(workspace):
                        restore = manager.runtime_active(home)
                        async with manager.index_maintenance(home):
                            await workspace_configs.update(
                                home, changes, remove_keys=remove
                            )
                            job.settings_applied = True
                job.stage = "registry"
                await asyncio.to_thread(_save, home, job)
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
                async with manager.index_maintenance(home):
                    for tenant, projects in batches:
                        async with self.projects.lock(tenant):
                            if shared and {
                                p.id for p in await self.projects.list_active(tenant)
                            } != {p.id for p in projects}:
                                raise RuntimeError("Projects changed")
                            for project in projects:
                                root = await self.projects.project_root(tenant, project)
                                # SQLite may briefly be unavailable as the server exits.
                                # Retry only absent bindings, never a conflicting identity.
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
                                await asyncio.to_thread(_save, home, job)
                                await self.embedding.rebuild(
                                    home,
                                    shared_name(project.id)
                                    if shared
                                    else project.memory_project_name,
                                    job.full,
                                )
                                job.stage = "verify"
                                await asyncio.to_thread(_save, home, job)
                                summary = await workspace_summary(
                                    home,
                                    root,
                                    project.memory_project_id,
                                    include_previews=False,
                                )
                                vectors = summary["vectors"]
                                if vectors["pending"] or (
                                    summary["notes"] and not vectors["total"]
                                ):
                                    raise RuntimeError("Incomplete index")
                                job.completed += 1
                job.stage = "restart"
                await asyncio.to_thread(_save, home, job)
                if not (await manager.ensure_api_server(home, self.root)).get(
                    "running"
                ):
                    raise RuntimeError("Restart failed")
                job.status = "succeeded"
        except asyncio.CancelledError:
            job.status = "interrupted"
            raise
        except Exception as exc:  # noqa: BLE001 - terminal boundary of the detached job
            job.status = "failed"
            if isinstance(exc, DimensionMismatch):
                job.error = "dimension_mismatch"
            elif isinstance(exc, TimeoutError):
                job.error = "timeout"
            elif isinstance(exc, EmbeddingRuntimeUnavailable):
                job.error = "runtime_missing"
            elif isinstance(exc, OSError):
                job.error = "storage"
            else:
                job.error = job.stage + "_failed"
            if restore and not manager.runtime_active(home):
                try:
                    runtime = await asyncio.wait_for(
                        manager.ensure_api_server(home, self.root), 60
                    )
                    job.recovery_failed = not runtime.get("running")
                except (TimeoutError, OSError, RuntimeError):
                    job.recovery_failed = True
        finally:
            job.finished_at = datetime.now(UTC)
            try:
                await asyncio.to_thread(_save, home, job)
            except OSError:
                job.status = "failed"
                job.error = "storage"
                self.unsaved[workspace.id] = job
