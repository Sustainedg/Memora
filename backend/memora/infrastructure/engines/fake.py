"""Pure in-memory knowledge engine used by contract and isolation tests."""

from __future__ import annotations

import asyncio
import contextvars
import os
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from memora.application.ports.engine import (
    AuthorizedSearchProject,
    EngineProjectBinding,
    KnowledgeEngine,
    ProjectRegistrationSpec,
)
from memora.domain.agents import IndexMode
from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineBindingMismatchError,
    EngineBusyError,
    EngineCapabilities,
    EngineDeploymentMode,
    EngineRuntimeStatus,
    EngineScope,
    EngineSearchHit,
    EngineUnavailableError,
    ProjectIndexSnapshot,
    ProxyResponse,
    VectorStats,
)


def _key(scope: EngineScope) -> str:
    return scope.scope_id


class _FakeRuntime:
    def __init__(self) -> None:
        self._running: dict[str, str] = {}
        self._ports: dict[str, int] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._claims: set[str] = set()
        self._maintenance: set[str] = set()
        self._install_lock = asyncio.Lock()
        self._install_requested = False
        self._platform_update = False
        self._switch_maintenance = False
        self._switch_operator: contextvars.ContextVar[bool] = contextvars.ContextVar(
            "fake_engine_switch_operator", default=False
        )
        self._publisher: Callable[[EngineScope], Awaitable[bool]] | None = None
        self._next_port = 43000
        self.installed = True

    def set_pre_start_hook(
        self, hook: Callable[[EngineScope], Awaitable[bool]] | None
    ) -> None:
        self._publisher = hook

    def is_running(self, scope: EngineScope) -> bool:
        return _key(scope) in self._running

    def running_url(self, scope: EngineScope) -> str | None:
        return self._running.get(_key(scope))

    async def ensure_ready(self, scope: EngineScope) -> EngineRuntimeStatus:
        key = _key(scope)
        operator = self._switch_operator.get()
        if self._platform_update:
            return EngineRuntimeStatus(
                running=False, maintenance=True, reason="Platform update in progress"
            )
        if self._switch_maintenance and not operator:
            return EngineRuntimeStatus(
                running=False, maintenance=True, reason="Engine switch maintenance"
            )
        if key in self._maintenance:
            return EngineRuntimeStatus(
                running=False, maintenance=True, reason="Index maintenance"
            )
        if self._install_lock.locked() and not operator:
            running = self._running.get(key)
            if running is None:
                return EngineRuntimeStatus(
                    running=False,
                    installing=True,
                    reason="Installation in progress",
                )
            return EngineRuntimeStatus(running=True, reason=None)
        async with self._locks.setdefault(key, asyncio.Lock()):
            publisher = self._publisher
            if publisher is not None and not await publisher(scope):
                return EngineRuntimeStatus(
                    running=False,
                    reason="Project registry could not be published",
                )
            if not self.installed:
                return EngineRuntimeStatus(
                    running=False, reason="Basic Memory is not installed"
                )
            if key not in self._running:
                self._ports[key] = self._next_port
                self._next_port += 1
                self._running[key] = f"http://127.0.0.1:{self._ports[key]}"
            return EngineRuntimeStatus(running=True, reason=None)

    async def restart(self, scope: EngineScope) -> bool:
        key = _key(scope)
        if (
            self._install_lock.locked()
            or self._platform_update
            or self._switch_maintenance
            or key in self._maintenance
            or key in self._claims
            or not self.installed
        ):
            return False
        self._running.pop(key, None)
        status = await self.ensure_ready(scope)
        return status.running

    async def stop_all(self) -> None:
        self._running.clear()
        self._ports.clear()

    def is_switch_maintenance_active(self) -> bool:
        return self._switch_maintenance

    def is_index_claimed(self, scope: EngineScope) -> bool:
        key = _key(scope)
        return key in self._claims or key in self._maintenance

    def claim_index(self, scope: EngineScope) -> bool:
        key = _key(scope)
        if (
            self._install_requested
            or self._platform_update
            or self._switch_maintenance
            or key in self._claims
            or key in self._maintenance
        ):
            return False
        self._claims.add(key)
        return True

    def release_index(self, scope: EngineScope) -> None:
        self._claims.discard(_key(scope))

    async def is_installed(self) -> bool:
        return self.installed

    @asynccontextmanager
    async def maintenance_session(self, scope: EngineScope):
        key = _key(scope)
        async with self._locks.setdefault(key, asyncio.Lock()):
            if (
                self._install_lock.locked()
                or self._platform_update
                or self._switch_maintenance
                or key in self._maintenance
            ):
                raise EngineBusyError("Runtime busy")
            self._maintenance.add(key)
            self._running.pop(key, None)
            self._ports.pop(key, None)
            try:
                yield
            finally:
                self._maintenance.discard(key)

    def claim_install(self) -> bool:
        if (
            self._install_requested
            or self._claims
            or self._maintenance
            or self._platform_update
            or self._switch_maintenance
            or self._install_lock.locked()
        ):
            return False
        self._install_requested = True
        return True

    def release_install(self) -> None:
        self._install_requested = False

    def claim_platform_update(self) -> bool:
        if (
            self._platform_update
            or self._install_requested
            or self._claims
            or self._maintenance
            or self._switch_maintenance
        ):
            return False
        self._platform_update = True
        return True

    def release_platform_update(self) -> None:
        self._platform_update = False

    def switch_maintenance_active(self) -> bool:
        return self._switch_maintenance

    def enter_switch_maintenance(self) -> None:
        self._switch_maintenance = True

    def leave_switch_maintenance(self) -> None:
        self._switch_maintenance = False

    @contextmanager
    def switch_operator(self) -> Iterator[None]:
        token = self._switch_operator.set(True)
        try:
            yield
        finally:
            self._switch_operator.reset(token)


@dataclass
class _Record:
    project_id: str
    engine_key: str
    root_path: Path
    is_default: bool
    state: str
    external_id: str
    internal_ref: int


class _FakeRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, dict[str, _Record]] = {}
        self._external_ids: dict[tuple[str, str], str] = {}
        self._internal_refs: dict[tuple[str, str], int] = {}
        self._next_internal: dict[str, int] = {}
        self._config: dict[str, dict[str, object]] = {}
        self._initialized: set[str] = set()
        self._status: dict[tuple[str, str], ProjectIndexSnapshot] = {}
        self._status_error: dict[tuple[str, str], Exception] = {}
        self._sync_error: Exception | None = None

    async def initialize_scope(
        self,
        scope: EngineScope,
        initial_root: Path,
        database_settings: dict[str, str],
    ) -> None:
        key = _key(scope)
        self._initialized.add(key)
        self._config[key] = dict(database_settings)
        self._entries.setdefault(key, {})
        self._entries[key].setdefault(
            "main",
            _Record(
                project_id="__initial__",
                engine_key="main",
                root_path=initial_root,
                is_default=True,
                state="active",
                external_id=str(uuid4()),
                internal_ref=1,
            ),
        )
        self._next_internal[key] = max(self._next_internal.get(key, 0), 1)

    async def publish_projects(
        self,
        scope: EngineScope,
        projects: Sequence[ProjectRegistrationSpec],
        *,
        reset: bool = False,
    ) -> None:
        key = _key(scope)
        self._initialized.add(key)
        entries: dict[str, _Record] = {}
        for project in projects:
            if project.state not in {"active", "provisioning"}:
                continue
            identity = (key, project.project_id)
            external = self._external_ids.setdefault(identity, str(uuid4()))
            if identity not in self._internal_refs:
                self._next_internal[key] = self._next_internal.get(key, 0) + 1
                self._internal_refs[identity] = self._next_internal[key]
            entries[project.engine_key] = _Record(
                project_id=project.project_id,
                engine_key=project.engine_key,
                root_path=project.root_path,
                is_default=project.is_default,
                state=project.state,
                external_id=external,
                internal_ref=self._internal_refs[identity],
            )
        if scope.mode == EngineDeploymentMode.ISOLATED and not entries:
            placeholder_root = (
                Path(scope.workspace_data_dir or "pending") / "memora-placeholder"
            )
            entries["memora-placeholder"] = _Record(
                project_id="__placeholder__",
                engine_key="memora-placeholder",
                root_path=placeholder_root,
                is_default=True,
                state="active",
                external_id=str(uuid4()),
                internal_ref=1,
            )
        self._entries[key] = entries

    async def registered_path_keys(self, scope: EngineScope) -> set[str]:
        return {
            self.normalize_path_key(record.root_path)
            for record in self._entries.get(_key(scope), {}).values()
        }

    async def registered_entries_by_path_key(
        self, scope: EngineScope
    ) -> dict[str, str]:
        result: dict[str, str] = {}
        try:
            for record in self._entries.get(_key(scope), {}).values():
                result[self.normalize_path_key(record.root_path)] = str(
                    record.root_path
                )
        except (OSError, RuntimeError):
            return result
        return result

    async def read_bindings(
        self, scope: EngineScope
    ) -> list[EngineProjectBinding] | None:
        key = _key(scope)
        if key not in self._initialized and key not in self._entries:
            return None
        return [
            EngineProjectBinding(
                external_id=record.external_id,
                root_path=record.root_path,
                internal_ref=record.internal_ref,
            )
            for record in self._entries.get(key, {}).values()
        ]

    async def resolve_bindings(
        self, scope: EngineScope, roots: set[Path]
    ) -> dict[Path, EngineProjectBinding]:
        expected = {root.resolve(): root for root in roots}
        matches: dict[Path, EngineProjectBinding] = {}
        for record in self._entries.get(_key(scope), {}).values():
            try:
                root = expected.get(record.root_path.resolve())
            except (OSError, RuntimeError, ValueError):
                continue
            if root is None:
                continue
            if root in matches or record.internal_ref <= 0:
                return {}
            matches[root] = EngineProjectBinding(
                external_id=record.external_id,
                root_path=record.root_path,
                internal_ref=record.internal_ref,
            )
        return matches

    async def sync_registry(self, scope: EngineScope) -> None:
        if self._sync_error is not None:
            raise self._sync_error
        self._initialized.add(_key(scope))

    async def relocate_project(
        self, scope: EngineScope, external_id: str, target_root: Path
    ) -> None:
        if not target_root.is_absolute():
            raise EngineBindingMismatchError("Invalid project registration")
        for record in self._entries.get(_key(scope), {}).values():
            if record.external_id == external_id:
                record.root_path = target_root
                return
        raise EngineUnavailableError("Project path update unavailable")

    async def index_status(
        self, scope: EngineScope, external_id: str
    ) -> ProjectIndexSnapshot:
        key = (_key(scope), external_id)
        if key in self._status_error:
            raise self._status_error[key]
        return self._status.get(
            key,
            ProjectIndexSnapshot(
                total_files=0,
                files_on_disk=0,
                phase="idle",
                last_indexed_at=None,
                stages={},
                observed_files={},
            ),
        )

    def normalize_path_key(self, path: Path | str) -> str:
        return os.path.normcase(str(Path(path).resolve()))


class _FakeSearch:
    def __init__(self) -> None:
        self._hits: dict[str, list[EngineSearchHit]] = {}
        self._errors: dict[str, Exception] = {}

    def seed_hits(self, scope: EngineScope, hits: Sequence[EngineSearchHit]) -> None:
        self._hits[_key(scope)] = list(hits)

    def seed_error(self, scope: EngineScope, error: Exception) -> None:
        self._errors[_key(scope)] = error

    def clear(self, scope: EngineScope) -> None:
        self._hits.pop(_key(scope), None)
        self._errors.pop(_key(scope), None)

    async def search(
        self,
        scope: EngineScope,
        targets: Sequence[AuthorizedSearchProject],
        query: str,
        mode: IndexMode,
        *,
        multi_project: bool,
    ) -> list[EngineSearchHit]:
        if _key(scope) in self._errors:
            raise self._errors[_key(scope)]
        allowed = {target.project_id: target for target in targets}
        hits = self._hits.get(_key(scope), [])
        for hit in hits:
            if hit.project_id not in allowed or not hit.file_path:
                raise EngineBindingMismatchError("Search result identity mismatch")
        return list(hits)


class _FakeIndexing:
    def __init__(self) -> None:
        self._vector_stats: dict[tuple[str, str], VectorStats] = {}
        self._checks: list[tuple[str, EmbeddingProbeConfig]] = []
        self._rebuilds: list[tuple[str, str, bool]] = []
        self.check_error: Exception | None = None
        self.reindex_error: Exception | None = None

    def set_vector_stats(
        self, scope: EngineScope, external_id: str, stats: VectorStats
    ) -> None:
        self._vector_stats[(_key(scope), external_id)] = stats

    async def check_embedding(
        self, scope: EngineScope, config: EmbeddingProbeConfig
    ) -> None:
        if self.check_error is not None:
            raise self.check_error
        self._checks.append((_key(scope), config))

    async def reindex_project(
        self, scope: EngineScope, engine_key: str, *, full: bool
    ) -> None:
        if self.reindex_error is not None:
            raise self.reindex_error
        self._rebuilds.append((_key(scope), engine_key, full))

    async def vector_stats(
        self, scope: EngineScope, external_id: str | None
    ) -> VectorStats:
        if not external_id:
            return VectorStats.unknown()
        return self._vector_stats.get((_key(scope), external_id), VectorStats.unknown())


class _FakeConfig:
    def __init__(self) -> None:
        self._config: dict[str, dict[str, object]] = {}
        self._initial_roots: dict[str, Path] = {}
        self._defaults: dict[str, object] = {
            "env": "dev",
            "log_level": "INFO",
            "default_search_type": "hybrid",
            "index_delay": 1000,
            "index_changes": True,
        }
        self._bounds: dict[str, tuple[float, float]] = {"index_delay": (1, 3600000)}
        self._choices: dict[str, set[str]] = {
            "env": {"dev", "user", "test"},
            "log_level": {"TRACE", "DEBUG", "INFO", "WARNING", "ERROR"},
            "default_search_type": {"text", "vector", "hybrid"},
        }
        self._booleans = {
            key for key, value in self._defaults.items() if isinstance(value, bool)
        }
        self.database_settings: dict[str, str] = {"database_backend": "sqlite"}

    def setting_schema(self) -> dict[str, object]:
        return {
            "defaults": dict(self._defaults),
            "bounds": dict(self._bounds),
            "choices": {key: sorted(value) for key, value in self._choices.items()},
        }

    def validate_settings(self, values: dict[str, object]) -> dict[str, object]:
        unknown = set(values) - self._defaults.keys()
        if unknown:
            raise ValueError("Unsupported settings")
        clean: dict[str, object] = {}
        for key, value in values.items():
            if key in self._booleans:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be a boolean")
            elif key in self._choices:
                if not isinstance(value, str) or value not in self._choices[key]:
                    raise ValueError(f"Invalid value for {key}")
            else:
                low, high = self._bounds[key]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not low <= value <= high
                ):
                    raise ValueError(f"{key} must be between {low} and {high}")
            clean[key] = value
        return clean

    async def read_raw_config(self, scope: EngineScope) -> dict[str, object]:
        return dict(self._config.get(_key(scope), {}))

    async def read_embedding_view(self, scope: EngineScope) -> dict[str, object]:
        config = await self.read_raw_config(scope)
        if not config:
            return {
                "configured": False,
                "provider": "fastembed",
                "model": "BAAI/bge-small-en-v1.5",
                "key_saved": False,
            }
        return {
            "configured": "semantic_embedding_model" in config,
            "provider": config.get("semantic_embedding_provider", "fastembed"),
            "model": config.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5"),
            "api_base": config.get("semantic_embedding_api_base"),
            "dimensions": config.get("semantic_embedding_dimensions"),
            "key_saved": bool(config.get("semantic_embedding_api_key")),
        }

    async def read_settings_view(self, scope: EngineScope) -> dict[str, object]:
        config = await self.read_raw_config(scope)
        values = {
            key: config.get(key, default) for key, default in self._defaults.items()
        }
        values["reranker_api_base"] = config.get("reranker_api_base")
        values["database_backend"] = config.get("database_backend", "sqlite")
        values["database_url_configured"] = bool(config.get("database_url"))
        values["semantic_embedding_api_key_configured"] = bool(
            config.get("semantic_embedding_api_key")
        )
        values["reranker_api_key_configured"] = bool(config.get("reranker_api_key"))
        return {
            **values,
            "overrides": [key for key in self._defaults if key in config],
            "schema": {
                key: {
                    "default": default,
                    "choices": sorted(self._choices.get(key, set())),
                    "bounds": self._bounds.get(key),
                }
                for key, default in self._defaults.items()
            },
            "editable_settings": {key: values[key] for key in self._defaults},
        }

    async def update_settings(
        self,
        scope: EngineScope,
        changes: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        clean = self.validate_settings(
            {key: value for key, value in changes.items() if key in self._defaults}
        )
        config = self._config.setdefault(_key(scope), {})
        for key in remove_keys:
            config.pop(key, None)
        config.update(changes | clean)
        return dict(config)

    async def requires_vector_rebuild(
        self,
        scope: EngineScope,
        current_config: dict[str, object],
        changes: dict[str, object],
    ) -> bool:
        return "semantic_embedding_model" in changes and (
            "semantic_embedding_model" in current_config
            or "semantic_embedding_provider" in current_config
        )

    def resolve_embedding_probe(
        self,
        current_config: dict[str, object],
        changes: dict[str, object],
        remove_keys: tuple[str, ...],
    ) -> EmbeddingProbeConfig:
        merged = dict(current_config) | dict(changes)
        for key in remove_keys:
            merged.pop(key, None)
        if (
            merged.get("semantic_embedding_api_key")
            and "semantic_embedding_api_key" not in changes
            and merged.get("semantic_embedding_api_base")
            != current_config.get("semantic_embedding_api_base")
        ):
            raise ValueError("服务地址已变更，请重新填写或清除密钥")
        return EmbeddingProbeConfig(
            provider=str(merged.get("semantic_embedding_provider", "fastembed")),
            model=str(merged.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5")),
            api_key=merged.get("semantic_embedding_api_key"),  # type: ignore[arg-type]
            api_base=merged.get("semantic_embedding_api_base"),  # type: ignore[arg-type]
            dimensions=merged.get("semantic_embedding_dimensions"),  # type: ignore[arg-type]
        )

    async def database_backend(self, scope: EngineScope) -> str:
        config = self._config.get(_key(scope), {})
        return str(config.get("database_backend", "sqlite"))

    def workspace_database_settings(self, workspace_id: str) -> dict[str, str]:
        return dict(self.database_settings)

    async def provision_workspace_database(self, workspace_id: str) -> dict[str, str]:
        return dict(self.database_settings)

    def initial_wizard_values(
        self,
        model_preset: str,
        *,
        embedding_model: str | None,
        dimensions: int | None,
        api_base: str | None,
        api_key: str | None,
        rerank: bool,
    ) -> dict[str, object]:
        model, dims = {
            "zh": ("BAAI/bge-small-zh-v1.5", 512),
            "en": ("BAAI/bge-small-en-v1.5", 384),
            "openai": ("text-embedding-3-small", 1536),
        }.get(model_preset, (embedding_model or "", dimensions or 0))
        values: dict[str, object] = {
            "semantic_embedding_provider": (
                "openai" if model_preset in {"openai", "custom"} else "fastembed"
            ),
            "semantic_embedding_model": model,
            "semantic_embedding_dimensions": dims,
            "reranker_enabled": rerank,
            "reranker_provider": "fastembed",
            "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
        }
        if model_preset in {"openai", "custom"}:
            if api_base:
                values["semantic_embedding_api_base"] = api_base
            if api_key:
                values["semantic_embedding_api_key"] = api_key
        return values


class _FakeProxy:
    def __init__(self, engine: FakeEngine) -> None:
        self._engine = engine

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
        self._engine.proxy_calls.append(
            {
                "scope": scope,
                "external_id": external_id,
                "method": method,
                "path": path,
                "query_params": list(query_params),
                "headers": dict(headers),
                "body": body,
            }
        )
        if self._engine.proxy_error is not None:
            raise self._engine.proxy_error
        if self._engine.proxy_response is not None:
            return self._engine.proxy_response
        return ProxyResponse(
            status_code=200,
            content=b"{}",
            media_type="application/json",
            headers={},
        )


@dataclass
class FakeEngine:
    capabilities: EngineCapabilities
    runtime: _FakeRuntime
    registry: _FakeRegistry
    search: _FakeSearch
    indexing: _FakeIndexing
    config: _FakeConfig
    proxy: _FakeProxy | None

    def __init__(
        self,
        *,
        supports_http_proxy: bool = True,
        with_proxy: bool = True,
        engine_id: str = "fake",
        display_name: str = "Fake Engine",
        shared_mode_getter=None,
    ) -> None:
        self._shared_mode_getter = shared_mode_getter
        self.capabilities = EngineCapabilities(
            engine_id=engine_id,
            display_name=display_name,
            modes=frozenset(
                {EngineDeploymentMode.ISOLATED, EngineDeploymentMode.SHARED}
            ),
            search_modes=frozenset({"indexed", "vector", "hybrid"}),
            supports_http_proxy=supports_http_proxy,
        )
        self.runtime = _FakeRuntime()
        self.registry = _FakeRegistry()
        self.search = _FakeSearch()
        self.indexing = _FakeIndexing()
        self.config = _FakeConfig()
        self.proxy = _FakeProxy(self) if with_proxy else None
        self.proxy_calls: list[dict[str, object]] = []
        self.proxy_error: Exception | None = None
        self.proxy_response: ProxyResponse | None = None

    def _is_shared_mode(self) -> bool:
        if self._shared_mode_getter is not None:
            return bool(self._shared_mode_getter())
        try:
            from memora.infrastructure.runtime.layout import shared_engine

            return shared_engine()
        except RuntimeError:
            return False

    def scope_for_workspace(self, workspace: object) -> EngineScope:
        if self._is_shared_mode():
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

    def as_knowledge_engine(self) -> KnowledgeEngine:
        return KnowledgeEngine(
            capabilities=self.capabilities,
            runtime=self.runtime,
            registry=self.registry,
            search=self.search,
            indexing=self.indexing,
            config=self.config,
            proxy=self.proxy,
            shared_mode_getter=self._is_shared_mode,
        )
