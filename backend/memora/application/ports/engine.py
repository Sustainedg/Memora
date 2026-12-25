"""Port protocols and path-bearing DTOs for the knowledge engine."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from memora.domain.agents import IndexMode
from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineCapabilities,
    EngineDeploymentMode,
    EngineRuntimeStatus,
    EngineScope,
    EngineSearchHit,
    ProjectIndexSnapshot,
    ProxyResponse,
    VectorStats,
)


@dataclass(frozen=True)
class ProjectRegistrationSpec:
    project_id: str
    engine_key: str
    root_path: Path
    is_default: bool
    state: str


@dataclass(frozen=True)
class EngineProjectBinding:
    external_id: str
    root_path: Path
    internal_ref: str | int | None = None


@dataclass(frozen=True)
class AuthorizedSearchProject:
    project_id: str
    external_id: str
    root_path: Path


class EngineRuntimePort(Protocol):
    def set_pre_start_hook(
        self, hook: Callable[[EngineScope], Awaitable[bool]] | None
    ) -> None: ...

    def is_running(self, scope: EngineScope) -> bool: ...

    def running_url(self, scope: EngineScope) -> str | None: ...

    def ensure_ready(self, scope: EngineScope) -> Awaitable[EngineRuntimeStatus]: ...

    def restart(self, scope: EngineScope) -> Awaitable[bool]: ...

    def stop_all(self) -> Awaitable[None]: ...

    def is_switch_maintenance_active(self) -> bool: ...

    def is_index_claimed(self, scope: EngineScope) -> bool: ...

    def claim_index(self, scope: EngineScope) -> bool: ...

    def release_index(self, scope: EngineScope) -> None: ...

    def is_installed(self) -> Awaitable[bool]: ...

    def maintenance_session(
        self, scope: EngineScope
    ) -> AbstractAsyncContextManager[None]: ...


class ProjectRegistryPort(Protocol):
    def initialize_scope(
        self,
        scope: EngineScope,
        initial_root: Path,
        database_settings: dict[str, str],
    ) -> Awaitable[None]: ...

    def publish_projects(
        self,
        scope: EngineScope,
        projects: Sequence[ProjectRegistrationSpec],
        *,
        reset: bool = False,
    ) -> Awaitable[None]: ...

    def registered_path_keys(self, scope: EngineScope) -> Awaitable[set[str]]: ...

    def registered_entries_by_path_key(
        self, scope: EngineScope
    ) -> Awaitable[dict[str, str]]: ...

    def read_bindings(
        self, scope: EngineScope
    ) -> Awaitable[list[EngineProjectBinding] | None]: ...

    def resolve_bindings(
        self, scope: EngineScope, roots: set[Path]
    ) -> Awaitable[dict[Path, EngineProjectBinding]]: ...

    def sync_registry(self, scope: EngineScope) -> Awaitable[None]: ...

    def relocate_project(
        self, scope: EngineScope, external_id: str, target_root: Path
    ) -> Awaitable[None]: ...

    def index_status(
        self, scope: EngineScope, external_id: str
    ) -> Awaitable[ProjectIndexSnapshot]: ...

    def normalize_path_key(self, path: Path | str) -> str: ...


class SearchEnginePort(Protocol):
    def search(
        self,
        scope: EngineScope,
        targets: Sequence[AuthorizedSearchProject],
        query: str,
        mode: IndexMode,
        *,
        multi_project: bool,
    ) -> Awaitable[list[EngineSearchHit]]: ...


class IndexingPort(Protocol):
    def check_embedding(
        self, scope: EngineScope, config: EmbeddingProbeConfig
    ) -> Awaitable[None]: ...

    def reindex_project(
        self, scope: EngineScope, engine_key: str, *, full: bool
    ) -> Awaitable[None]: ...

    def vector_stats(
        self, scope: EngineScope, external_id: str | None
    ) -> Awaitable[VectorStats]: ...


class EngineConfigPort(Protocol):
    def setting_schema(self) -> dict[str, object]: ...

    def validate_settings(self, values: dict[str, object]) -> dict[str, object]: ...

    def read_raw_config(self, scope: EngineScope) -> Awaitable[dict[str, object]]: ...

    def read_embedding_view(
        self, scope: EngineScope
    ) -> Awaitable[dict[str, object]]: ...

    def read_settings_view(
        self, scope: EngineScope
    ) -> Awaitable[dict[str, object]]: ...

    def update_settings(
        self,
        scope: EngineScope,
        changes: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> Awaitable[dict[str, object]]: ...

    def requires_vector_rebuild(
        self,
        scope: EngineScope,
        current_config: dict[str, object],
        changes: dict[str, object],
    ) -> Awaitable[bool]: ...

    def resolve_embedding_probe(
        self,
        current_config: dict[str, object],
        changes: dict[str, object],
        remove_keys: tuple[str, ...],
    ) -> EmbeddingProbeConfig: ...

    def database_backend(self, scope: EngineScope) -> Awaitable[str]: ...

    def workspace_database_settings(self, workspace_id: str) -> dict[str, str]: ...

    def provision_workspace_database(
        self, workspace_id: str
    ) -> Awaitable[dict[str, str]]: ...

    def initial_wizard_values(
        self,
        model_preset: str,
        *,
        embedding_model: str | None,
        dimensions: int | None,
        api_base: str | None,
        api_key: str | None,
        rerank: bool,
    ) -> dict[str, object]: ...


class EngineProxyPort(Protocol):
    def forward_project_request(
        self,
        scope: EngineScope,
        external_id: str,
        *,
        method: str,
        path: str,
        query_params: list[tuple[str, str]],
        headers: dict[str, str],
        body: bytes,
    ) -> Awaitable[ProxyResponse]: ...


@dataclass(frozen=True)
class KnowledgeEngine:
    capabilities: EngineCapabilities
    runtime: EngineRuntimePort
    registry: ProjectRegistryPort
    search: SearchEnginePort
    indexing: IndexingPort
    config: EngineConfigPort
    proxy: EngineProxyPort | None = None
    upgrades: object | None = None
    shared_mode_getter: Callable[[], bool] = field(
        default_factory=lambda: lambda: False, repr=False, compare=False
    )

    def scope_for_workspace(self, workspace: object) -> EngineScope:
        if self.shared_mode_getter():
            return self.shared_scope()
        owner_id = getattr(workspace, "owner_id", None)
        data_dir = getattr(workspace, "data_dir", None)
        return EngineScope(
            scope_id=str(workspace.id),
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=str(owner_id) if owner_id is not None else None,
            workspace_data_dir=str(data_dir) if data_dir is not None else None,
        )

    @staticmethod
    def shared_scope() -> EngineScope:
        return EngineScope(scope_id="shared-engine", mode=EngineDeploymentMode.SHARED)
