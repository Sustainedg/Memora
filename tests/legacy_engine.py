"""Test-side legacy engine adapter for relocation integration fixtures.

Production code always talks to ``KnowledgeEngine`` ports. These fixtures
predate the migration and patch storage-facing helper functions; this adapter
keeps those patch points alive in tests without retaining a second production
code path.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from memora.application.ports.engine import (
    AuthorizedSearchProject,
    EngineProjectBinding,
    KnowledgeEngine,
    ProjectRegistrationSpec,
)
from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineDeploymentMode,
    EngineRuntimeStatus,
    EngineScope,
    EngineSearchHit,
    EngineUnavailableError,
    ProjectIndexSnapshot,
    ProxyResponse,
)
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.engines.basic_memory import db_inspector
from memora.infrastructure.engines.basic_memory.config_store import (
    BasicMemoryConfigStore,
)
from memora.infrastructure.engines.basic_memory.registry_client import (
    project_index_status_at_url,
    sync_registry_at_url,
    update_project_path_at_url,
)
from memora.infrastructure.engines.basic_memory.runtime import default_runtime
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope


def registry_key(raw: str) -> str:
    return os.path.normcase(str(Path(raw).resolve()))


async def read_project_registry(
    storage: object,
) -> list[tuple[int, str, str]] | None:
    try:
        config = await workspace_configs.read(storage)
    except (OSError, ValueError):
        return None
    return await db_inspector.read_project_registry(storage, config)


def runtime_active(home: object) -> bool:
    return default_runtime().runtime_active(getattr(home, "engine_start_dir", home))


def running_runtime_url(home: object) -> str | None:
    return default_runtime().running_runtime_url(
        getattr(home, "engine_start_dir", home)
    )


async def sync_registry(url: object) -> None:
    await sync_registry_at_url(url)


async def update_project_path(url: object, external_id: str, target: Path) -> None:
    await update_project_path_at_url(url, external_id, target)


async def project_index_status(url: object, external_id: str) -> dict[str, object]:
    return await project_index_status_at_url(url, external_id)


@asynccontextmanager
async def index_maintenance(home: object):
    async with default_runtime().index_maintenance(home):  # type: ignore[arg-type]
        yield


class _Entry:
    def __init__(self, project: ProjectRegistrationSpec) -> None:
        self.id = project.project_id
        self.state = project.state
        self.memory_project_name = project.engine_key
        self.root_path = str(project.root_path)
        self.is_default = project.is_default


class _CompatConfig:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._base = BasicMemoryConfigStore(root)

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._root)

    async def read_raw_config(self, scope: EngineScope) -> dict[str, object]:
        return await workspace_configs.read(self._storage(scope))

    async def update_settings(
        self,
        scope: EngineScope,
        changes: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        return await workspace_configs.update(
            self._storage(scope), changes, remove_keys
        )

    def setting_schema(self) -> dict[str, object]:
        return self._base.setting_schema()

    def validate_settings(self, values: dict[str, object]) -> dict[str, object]:
        return self._base.validate_settings(values)

    async def read_embedding_view(self, scope: EngineScope) -> dict[str, object]:
        return await self._base.read_embedding_view(scope)

    async def read_settings_view(self, scope: EngineScope) -> dict[str, object]:
        return await self._base.read_settings_view(scope)

    async def requires_vector_rebuild(
        self,
        scope: EngineScope,
        current_config: dict[str, object],
        changes: dict[str, object],
    ) -> bool:
        return await self._base.requires_vector_rebuild(scope, current_config, changes)

    def resolve_embedding_probe(
        self,
        current_config: dict[str, object],
        changes: dict[str, object],
        remove_keys: tuple[str, ...],
    ) -> EmbeddingProbeConfig:
        return self._base.resolve_embedding_probe(current_config, changes, remove_keys)

    async def database_backend(self, scope: EngineScope) -> str:
        config = await self.read_raw_config(scope)
        return str(config.get("database_backend", "sqlite"))

    def workspace_database_settings(self, workspace_id: str) -> dict[str, str]:
        return self._base.workspace_database_settings(workspace_id)

    async def provision_workspace_database(self, workspace_id: str) -> dict[str, str]:
        return await self._base.provision_workspace_database(workspace_id)

    def initial_wizard_values(self, *args, **kwargs) -> dict[str, object]:
        return self._base.initial_wizard_values(*args, **kwargs)


class _CompatRuntime:
    def __init__(self, root: Path, runtime_ensure) -> None:
        self._root = root
        self._runtime_ensure = runtime_ensure
        self._urls: dict[str, str] = {}
        self._storage_cache: dict[str, object] = {}

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._root)

    def set_pre_start_hook(self, hook) -> None:
        default_runtime().set_pre_start_hook(hook)

    def is_running(self, scope: EngineScope) -> bool:
        return runtime_active(self._storage(scope).engine_start_dir)

    def running_url(self, scope: EngineScope) -> str | None:
        if scope.scope_id in self._urls:
            return self._urls[scope.scope_id]
        return running_runtime_url(self._storage(scope).engine_start_dir)

    async def ensure_ready(self, scope: EngineScope) -> EngineRuntimeStatus:
        storage = self._storage(scope)
        if self._runtime_ensure is not None:
            result = await self._runtime_ensure(storage, self._root)
        else:
            status = await default_runtime().ensure_ready(scope)
            return status
        reason = result.get("reason")
        text = str(reason) if isinstance(reason, str) else None
        running = bool(result.get("running"))
        url = result.get("url")
        if running and isinstance(url, str):
            self._urls[scope.scope_id] = url
        return EngineRuntimeStatus(
            running=running,
            installing=text == "Installation in progress",
            maintenance=text
            in {
                "Engine switch maintenance",
                "Index maintenance",
                "Platform update in progress",
            },
            reason=text,
        )

    async def restart(self, scope: EngineScope) -> bool:
        return await default_runtime().restart(scope)

    async def stop_all(self) -> None:
        await default_runtime().stop_all()

    def is_switch_maintenance_active(self) -> bool:
        return default_runtime().is_switch_maintenance_active()

    def is_index_claimed(self, scope: EngineScope) -> bool:
        return default_runtime().is_index_claimed(scope)

    def claim_index(self, scope: EngineScope) -> bool:
        return default_runtime().claim_index(scope)

    def release_index(self, scope: EngineScope) -> None:
        default_runtime().release_index(scope)

    async def is_installed(self) -> bool:
        return await default_runtime().is_installed()

    @asynccontextmanager
    async def maintenance_session(self, scope: EngineScope):
        async with index_maintenance(self._storage(scope)):
            yield


class _CompatRegistry:
    def __init__(self, root: Path, runtime: _CompatRuntime) -> None:
        self._root = root
        self._runtime = runtime

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._root)

    async def initialize_scope(
        self,
        scope: EngineScope,
        initial_root: Path,
        database_settings: dict[str, str],
    ) -> None:
        await workspace_configs.initialize(
            self._storage(scope), initial_root, database_settings
        )

    async def publish_projects(
        self,
        scope: EngineScope,
        projects: Sequence[ProjectRegistrationSpec],
        *,
        reset: bool = False,
    ) -> None:
        storage = self._storage(scope)
        entries = [_Entry(project) for project in projects]
        shared = scope.mode == EngineDeploymentMode.SHARED
        try:
            await workspace_configs.sync_project_registry(
                storage,
                entries,
                shared=shared,
                reset=reset,
                main_root=getattr(storage, "main_root", None) if shared else None,
            )
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registration unavailable") from error

    async def registered_path_keys(self, scope: EngineScope) -> set[str]:
        return await workspace_configs.registered_path_keys(self._storage(scope))

    async def registered_entries_by_path_key(
        self, scope: EngineScope
    ) -> dict[str, str]:
        try:
            config = await workspace_configs.read(self._storage(scope))
        except (OSError, ValueError):
            return {}
        entries = config.get("projects") if isinstance(config, dict) else None
        if not isinstance(entries, dict):
            return {}
        result: dict[str, str] = {}
        for value in entries.values():
            raw = value.get("path") if isinstance(value, dict) else value
            if isinstance(raw, str) and raw and os.path.isabs(raw):
                try:
                    result[registry_key(raw)] = raw
                except (OSError, RuntimeError):
                    continue
        return result

    async def read_bindings(
        self, scope: EngineScope
    ) -> list[EngineProjectBinding] | None:
        rows = await read_project_registry(self._storage(scope))
        if rows is None:
            return None
        return [
            EngineProjectBinding(
                external_id=str(external),
                root_path=Path(raw),
                internal_ref=internal,
            )
            for internal, external, raw in rows
            if isinstance(raw, str)
        ]

    @staticmethod
    def _match_bindings(
        rows: list[tuple[int, str, str]], roots: set[Path]
    ) -> dict[Path, EngineProjectBinding]:
        expected = {Path(os.path.realpath(str(root))): root for root in roots}
        matches: dict[Path, EngineProjectBinding] = {}
        for internal, external, raw in rows:
            try:
                root = expected.get(Path(os.path.realpath(str(raw))))
            except (OSError, RuntimeError, ValueError):
                continue
            if root is None:
                continue
            if root in matches or type(internal) is not int or internal <= 0:
                return {}
            matches[root] = EngineProjectBinding(
                external_id=str(external),
                root_path=Path(raw),
                internal_ref=internal,
            )
        return matches

    async def resolve_bindings(
        self, scope: EngineScope, roots: set[Path]
    ) -> dict[Path, EngineProjectBinding]:
        rows = await read_project_registry(self._storage(scope))
        if rows is None:
            return {}
        return await asyncio.to_thread(self._match_bindings, rows, roots)

    async def sync_registry(self, scope: EngineScope) -> None:
        url = self._runtime.running_url(scope)
        if url is None:
            url = running_runtime_url(self._storage(scope).engine_start_dir)
        try:
            await sync_registry(url)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registration unavailable") from error

    async def relocate_project(
        self, scope: EngineScope, external_id: str, target_root: Path
    ) -> None:
        url = self._runtime.running_url(scope)
        if url is None:
            url = running_runtime_url(self._storage(scope).engine_start_dir)
        try:
            await update_project_path(url, external_id, target_root)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project path update unavailable") from error

    async def index_status(
        self, scope: EngineScope, external_id: str
    ) -> ProjectIndexSnapshot:
        url = self._runtime.running_url(scope)
        if url is None:
            url = running_runtime_url(self._storage(scope).engine_start_dir)
        try:
            status = await project_index_status(url, external_id)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project index status unavailable") from error
        return ProjectIndexSnapshot(
            total_files=status.get("total_files"),
            files_on_disk=status.get("files_on_disk"),
            phase=status.get("phase"),
            last_indexed_at=status.get("last_indexed_at"),
            stages=status.get("stages", {}),
            observed_files=status.get("observed_files", {}),
        )

    def normalize_path_key(self, path: Path | str) -> str:
        return registry_key(str(path))


class _CompatIndexing:
    def __init__(self, root: Path) -> None:
        from memora.infrastructure.engines.basic_memory.indexing_adapter import (
            BasicMemoryIndexingAdapter,
        )
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
        )

        self._adapter = BasicMemoryIndexingAdapter(
            BasicMemoryRuntime(root),
            BasicMemoryConfigStore(root),
            data_root=root,
        )

    async def vector_stats(self, scope, external_id):
        # Use the actual config read path for legacy fixtures.
        old = self._adapter._config
        self._adapter._config = _CompatConfig(self._adapter._data_root or Path())
        try:
            return await self._adapter.vector_stats(scope, external_id)
        finally:
            self._adapter._config = old

    async def check_embedding(self, scope, config):
        await self._adapter.check_embedding(scope, config)

    async def reindex_project(self, scope, engine_key, *, full: bool) -> None:
        await self._adapter.reindex_project(scope, engine_key, full=full)


class _CompatSearch:
    async def search(
        self,
        scope: EngineScope,
        targets: Sequence[AuthorizedSearchProject],
        query: str,
        mode: str,
        *,
        multi_project: bool,
    ) -> list[EngineSearchHit]:
        return []


class _CompatProxy:
    async def forward_project_request(
        self,
        scope: EngineScope,
        external_id: str,
        *,
        method: str,
        path: str,
        query_params: list[tuple[str, str]],
        headers: dict[str, str],
        body: bytes,
    ) -> ProxyResponse:
        raise EngineUnavailableError("Proxy is unavailable in tests")


class CompatEngine(KnowledgeEngine):
    """Test-only engine assembly that routes ports through legacy helpers."""

    def __init__(self, root: Path, runtime_ensure=None) -> None:
        from memora.infrastructure.engines.factory import build_engine

        runtime = _CompatRuntime(root, runtime_ensure)
        super().__init__(
            capabilities=build_engine(root).capabilities,
            runtime=runtime,
            registry=_CompatRegistry(root, runtime),
            search=_CompatSearch(),
            indexing=_CompatIndexing(root),
            config=_CompatConfig(root),
            proxy=_CompatProxy(),
        )

    def scope_for_workspace(self, workspace: object) -> EngineScope:
        return EngineScope(
            scope_id=str(workspace.id),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(getattr(workspace, "owner_id", "")) or None,
            workspace_data_dir=str(getattr(workspace, "data_dir", "")),
        )

    @staticmethod
    def shared_scope() -> EngineScope:
        return EngineScope(scope_id="shared-engine", mode=EngineDeploymentMode.SHARED)


def compat_engine(root: Path, runtime_ensure=None) -> CompatEngine:
    return CompatEngine(root, runtime_ensure)
