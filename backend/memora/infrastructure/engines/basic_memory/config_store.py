"""Basic Memory configuration rules behind the engine configuration port."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

from sqlalchemy.engine import make_url

from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineDeploymentMode,
    EngineScope,
    EngineSettingsInvalidError,
)
from memora.infrastructure.deployment import data_root as resolve_data_root
from memora.infrastructure.deployment import load_config
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope
from memora.infrastructure.project_storage import ensure_managed_directory
from memora.infrastructure.runtime.layout import shared_name

logger = logging.getLogger(__name__)

#: Top level key holding entries that were removed from the Basic Memory project
#: map. Basic Memory ignores unknown top level keys, so the record never makes
#: the engine scan an unauthorized path.
ISOLATED_PROJECTS_KEY = "memora_isolated_projects"

#: Name of the controlled empty project that keeps Basic Memory from seeding
#: its own "main" project when the platform has no active project. The value is
#: already in Basic Memory's permalink form so a restart never renames it.
PLACEHOLDER_PROJECT_NAME = "memora-placeholder"

#: Entry fields the platform owns and always rewrites.
MANAGED_ENTRY_FIELDS = ("path", "mode")

WORKSPACE_SETTING_DEFAULTS: dict[str, object] = {
    "env": "dev",
    "log_level": "INFO",
    "semantic_vector_index": "pgvector",
    "semantic_embedding_batch_size": 64,
    "semantic_embedding_request_concurrency": 4,
    "semantic_embedding_timeout": 30.0,
    "semantic_embedding_sync_batch_size": 100,
    "semantic_vector_k": 100,
    "semantic_min_similarity": 0.55,
    "default_search_type": "hybrid",
    "reranker_enabled": False,
    "reranker_provider": "fastembed",
    "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
    "reranker_candidates": 20,
    "index_changes": True,
    "index_batch_size": 32,
    "index_parse_max_concurrent": 8,
    "index_entity_max_concurrent": 4,
    "index_delay": 1000,
    "index_metadata_update_max_concurrent": 4,
    "index_batch_max_bytes": 8388608,
    "reranker_max_document_chars": 2000,
    "reranker_timeout": 30.0,
    "update_permalinks_on_move": False,
    "skip_initialization_sync": False,
    "semantic_postgres_prepare_concurrency": 4,
    "watch_project_reload_interval": 300,
    "date_order": "YMD",
    "kebab_filenames": False,
    "write_note_overwrite_default": False,
    "read_only": False,
    "enable_posix_tools": False,
    "enable_project_delete": False,
    "ensure_frontmatter_on_sync": True,
    "permalinks_include_project": False,
    "cli_output_style": "rich",
    "auto_update": False,
    "update_check_interval": 86400,
}
WORKSPACE_SETTING_BOUNDS: dict[str, tuple[float, float]] = {
    "semantic_embedding_batch_size": (1, 4096),
    "semantic_embedding_request_concurrency": (1, 128),
    "semantic_embedding_timeout": (1, 600),
    "semantic_embedding_sync_batch_size": (1, 10000),
    "semantic_vector_k": (1, 1000),
    "semantic_min_similarity": (0, 1),
    "reranker_candidates": (1, 1000),
    "index_batch_size": (1, 10000),
    "index_parse_max_concurrent": (1, 128),
    "index_entity_max_concurrent": (1, 128),
    "index_delay": (1, 3600000),
    "index_metadata_update_max_concurrent": (1, 128),
    "index_batch_max_bytes": (1, 134217728),
    "reranker_max_document_chars": (0, 1000000),
    "reranker_timeout": (1, 600),
    "semantic_postgres_prepare_concurrency": (1, 16),
    "watch_project_reload_interval": (1, 3600),
    "update_check_interval": (60, 31536000),
}
WORKSPACE_SETTING_CHOICES: dict[str, set[str]] = {
    "env": {"dev", "user", "test"},
    "log_level": {"TRACE", "DEBUG", "INFO", "WARNING", "ERROR"},
    "semantic_vector_index": {"pgvector", "milvus"},
    "default_search_type": {"text", "vector", "hybrid"},
    "reranker_provider": {"fastembed", "openai", "litellm"},
    "date_order": {"YMD", "DMY", "MDY"},
    "cli_output_style": {"rich", "plain"},
}
WORKSPACE_SETTING_TEXT = {"reranker_model"}
WORKSPACE_SETTING_BOOLEANS = {
    key for key, value in WORKSPACE_SETTING_DEFAULTS.items() if isinstance(value, bool)
}


def validate_workspace_settings(values: dict[str, object]) -> dict[str, object]:
    """Return only supported, type-checked settings or raise ``ValueError``."""
    unknown = set(values) - WORKSPACE_SETTING_DEFAULTS.keys()
    if unknown:
        raise ValueError("Unsupported settings")

    clean: dict[str, object] = {}
    for key, value in values.items():
        if key in WORKSPACE_SETTING_BOOLEANS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        elif key in WORKSPACE_SETTING_CHOICES:
            if (
                not isinstance(value, str)
                or value not in WORKSPACE_SETTING_CHOICES[key]
            ):
                raise ValueError(f"Invalid value for {key}")
        elif key in WORKSPACE_SETTING_TEXT:
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError(
                    f"{key} must be a non-empty string under 200 characters"
                )
        else:
            low, high = WORKSPACE_SETTING_BOUNDS[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or (
                    type(WORKSPACE_SETTING_DEFAULTS[key]) is int
                    and not isinstance(value, int)
                )
                or not low <= value <= high
            ):
                raise ValueError(f"{key} must be between {low} and {high}")
        clean[key] = value
    return clean


def _postgres_url() -> str | None:
    config = load_config(resolve_data_root())
    if config and make_url(config.database_url).drivername in {
        "postgresql",
        "postgresql+asyncpg",
    }:
        return config.database_url
    return None


POSTGRES_ADMIN_URL = _postgres_url()


class ProjectRegistryEntry(Protocol):
    """Project data needed to maintain Basic Memory's local project map."""

    id: str
    state: str
    memory_project_name: str
    root_path: str
    is_default: bool


class ConfigStorage(Protocol):
    """Explicit storage paths owned by one user or the shared engine."""

    config_file: Path
    config_dir: Path
    engine_start_dir: Path
    placeholder_dir: Path
    data_root: Path


class BasicMemoryConfigStore:
    def __init__(self, data_root: Path | None = None) -> None:
        self._lock = asyncio.Lock()
        self._data_root = Path(data_root) if data_root is not None else None

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    async def read(self, storage: ConfigStorage) -> dict[str, object]:
        return await asyncio.to_thread(self._read, storage)

    async def registered_path_keys(self, storage: ConfigStorage) -> set[str]:
        """Return normalized paths currently registered, without modifying config."""
        return await asyncio.to_thread(self._registered_path_keys, storage)

    def _registered_path_keys(self, storage: ConfigStorage) -> set[str]:
        config = self._read(storage)
        entries = config.get("projects")
        if not isinstance(entries, dict):
            return set()
        keys: set[str] = set()
        for value in entries.values():
            key = self._path_key(value)
            if key is not None:
                keys.add(key)
        return keys

    async def initialize(
        self,
        storage: ConfigStorage,
        main_root: Path,
        settings: dict[str, str],
    ) -> None:
        async with self._lock:
            await asyncio.to_thread(self._initialize, storage, main_root, settings)

    async def update(
        self,
        storage: ConfigStorage,
        values: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        async with self._lock:
            return await asyncio.to_thread(self._update, storage, values, remove_keys)

    async def sync_project_registry(
        self,
        storage: ConfigStorage,
        projects: Sequence[ProjectRegistryEntry],
        *,
        shared: bool = False,
        reset: bool = False,
        main_root: Path | None = None,
    ) -> None:
        """Synchronize platform Project entries while preserving other settings."""
        async with self._lock:
            await asyncio.to_thread(
                self._sync_project_registry,
                storage,
                projects,
                shared=shared,
                reset=reset,
                main_root=main_root,
            )

    def _sync_project_registry(
        self,
        storage: ConfigStorage,
        projects: Sequence[ProjectRegistryEntry],
        *,
        shared: bool = False,
        reset: bool = False,
        main_root: Path | None = None,
    ) -> None:
        """Publish only authorized projects and keep every other BM field intact."""
        config = self._read(storage)
        original = json.dumps(config)
        raw_entries = config.get("projects")
        if raw_entries is None:
            entries: dict[str, object] = {}
        elif isinstance(raw_entries, dict) and all(
            isinstance(key, str) for key in raw_entries
        ):
            entries = cast(dict[str, object], raw_entries)
        else:
            raise ValueError("Basic Memory projects 配置必须是对象")

        managed: dict[str, ProjectRegistryEntry] = {}
        for project in projects:
            if project.state not in {"active", "provisioning"}:
                continue
            name = shared_name(project.id) if shared else project.memory_project_name
            managed[name] = project

        # Basic Memory rewrites project keys to its permalink form, so an
        # existing entry is recognized by its path as well. Reusing that key
        # keeps the map stable instead of publishing the same directory twice.
        key_by_path: dict[str, str] = {}
        for name, value in entries.items():
            key = self._path_key(value)
            if key is not None:
                key_by_path[key] = name
        resolved: dict[str, ProjectRegistryEntry] = {}
        for name, project in managed.items():
            existing = key_by_path.get(
                self._path_key(Path(project.root_path).resolve())
            )
            resolved[existing or name] = project

        shared_main: dict[str, object] | None = None
        if shared:
            if reset and main_root is None:
                raise ValueError("共享引擎需要受控的 main 目录")
            # A rebuild only replaces the project map. Each entry keeps its own
            # unmanaged fields, so a restart never discards them.
            shared_main = self._merge_entry(entries.get("main"), main_root)
            config["default_project"] = "main"

        published: dict[str, object] = {}
        isolated: dict[str, object] = {}
        for name, project in resolved.items():
            published[name] = self._merge_project_entry(entries.get(name), project)
        if shared and shared_main is not None:
            published["main"] = shared_main
        for name, value in entries.items():
            if name not in published:
                # Unknown, archived or conflicting entries never reach Basic
                # Memory: an unauthorized path must not be scanned again.
                isolated[name] = value
        if not shared and not resolved:
            # Without a managed project Basic Memory would seed its own "main"
            # project at BASIC_MEMORY_HOME. The platform publishes its
            # controlled empty directory under a name it never reuses, so an
            # archived project directory can not be registered again.
            published[PLACEHOLDER_PROJECT_NAME] = {
                "path": str(storage.placeholder_dir.resolve()),
                "mode": "local",
            }

        config["projects"] = published
        if isolated:
            config[ISOLATED_PROJECTS_KEY] = isolated
            logger.warning(
                "已隔离未授权的 Basic Memory 项目条目：%s", "、".join(sorted(isolated))
            )
        else:
            config.pop(ISOLATED_PROJECTS_KEY, None)

        default = next(
            (project for project in resolved.values() if project.is_default),
            None,
        )
        if shared:
            config["default_project"] = "main"
        elif default is not None:
            config["default_project"] = next(
                name for name, project in resolved.items() if project is default
            )
        elif PLACEHOLDER_PROJECT_NAME in published:
            config["default_project"] = PLACEHOLDER_PROJECT_NAME
        else:
            config["default_project"] = None

        if json.dumps(config) != original:
            self._write(storage.config_file, config)

    @staticmethod
    def _entry_path(value: object) -> Path | None:
        """The absolute path recorded by one entry, if it has a usable one."""
        raw = value.get("path") if isinstance(value, dict) else value
        if not isinstance(raw, str) or not raw:
            return None
        path = Path(raw)
        return path if path.is_absolute() else None

    @classmethod
    def _path_key(cls, value: object) -> str | None:
        """Normalize a recorded path so Basic Memory's key rewrites still match."""
        path = cls._entry_path(value) if not isinstance(value, Path) else value
        if path is None:
            return None
        try:
            return os.path.normcase(str(path.resolve()))
        except (OSError, RuntimeError):
            return None

    @staticmethod
    def _merge_project_entry(
        value: object, project: ProjectRegistryEntry
    ) -> dict[str, object]:
        """Replace the managed fields and keep the project's other settings."""
        entry = BasicMemoryConfigStore._unmanaged_fields(value)
        entry["path"] = str(Path(project.root_path).resolve())
        entry["mode"] = "local"
        return entry

    @staticmethod
    def _merge_entry(value: object, main_root: Path | None) -> dict[str, object]:
        """Keep a shared engine entry, replacing its path when it is known."""
        entry = BasicMemoryConfigStore._unmanaged_fields(value)
        if main_root is not None:
            entry["path"] = str(main_root.resolve())
        entry.setdefault("mode", "local")
        return entry

    @staticmethod
    def _unmanaged_fields(value: object) -> dict[str, object]:
        """Read the fields of one entry that the platform does not manage."""
        if isinstance(value, str):
            return {"path": value}
        if isinstance(value, dict):
            return {
                str(key): item
                for key, item in value.items()
                if key not in MANAGED_ENTRY_FIELDS
            }
        return {}

    def _read(self, storage: ConfigStorage) -> dict[str, object]:
        config_path = storage.config_file
        if not config_path.exists():
            return {}
        value: object = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not all(
            isinstance(key, str) for key in value
        ):
            raise ValueError("Workspace config must be a JSON object")
        return cast(dict[str, object], value)

    def _initialize(
        self,
        storage: ConfigStorage,
        main_root: Path,
        settings: dict[str, str],
    ) -> None:
        config_dir = ensure_managed_directory(storage, storage.config_dir)
        main_root = ensure_managed_directory(storage, main_root)
        if os.name != "nt":
            config_dir.chmod(0o700)
            main_root.chmod(0o700)
        config = dict(settings)
        config.update(
            projects={"main": {"path": str(main_root.resolve()), "mode": "local"}},
            default_project="main",
        )
        self._write(storage.config_file, config)

    def _update(
        self,
        storage: ConfigStorage,
        values: dict[str, object],
        remove_keys: tuple[str, ...],
    ) -> dict[str, object]:
        config = self._read(storage)
        for key in remove_keys:
            config.pop(key, None)
        config.update(values)
        self._write(storage.config_file, config)
        return config

    @staticmethod
    def _write(config_path: Path, config: dict[str, object]) -> None:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = config_path.with_name(f"{config_path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            if os.name != "nt":
                temporary.chmod(0o600)
            temporary.replace(config_path)
            if os.name != "nt":
                config_path.chmod(0o600)
        finally:
            temporary.unlink(missing_ok=True)

    async def read_raw_config(self, scope: EngineScope) -> dict[str, object]:
        return await self.read(self._storage(scope))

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
            key: config.get(key, default)
            for key, default in WORKSPACE_SETTING_DEFAULTS.items()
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
            "overrides": [key for key in WORKSPACE_SETTING_DEFAULTS if key in config],
            "schema": {
                key: {
                    "default": default,
                    "choices": sorted(WORKSPACE_SETTING_CHOICES.get(key, set())),
                    "bounds": WORKSPACE_SETTING_BOUNDS.get(key),
                }
                for key, default in WORKSPACE_SETTING_DEFAULTS.items()
            },
            "editable_settings": {
                key: values[key] for key in WORKSPACE_SETTING_DEFAULTS
            },
        }

    def setting_schema(self) -> dict[str, object]:
        return {
            "defaults": dict(WORKSPACE_SETTING_DEFAULTS),
            "bounds": dict(WORKSPACE_SETTING_BOUNDS),
            "choices": {
                key: sorted(value) for key, value in WORKSPACE_SETTING_CHOICES.items()
            },
        }

    def validate_settings(self, values: dict[str, object]) -> dict[str, object]:
        return validate_workspace_settings(values)

    async def update_settings(
        self,
        scope: EngineScope,
        changes: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        return await self.update(self._storage(scope), changes, remove_keys=remove_keys)

    async def requires_vector_rebuild(
        self,
        scope: EngineScope,
        current_config: dict[str, object],
        changes: dict[str, object],
    ) -> bool:
        if "semantic_embedding_model" not in changes:
            return False
        if scope.mode == EngineDeploymentMode.SHARED:
            return True
        if current_config.get("database_backend") == "postgres":
            return True
        storage = self._storage(scope)
        return await asyncio.to_thread(storage.database.exists)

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
            raise EngineSettingsInvalidError("服务地址已变更，请重新填写或清除密钥")
        api_key = merged.get("semantic_embedding_api_key")
        api_base = merged.get("semantic_embedding_api_base")
        dimensions = merged.get("semantic_embedding_dimensions")
        return EmbeddingProbeConfig(
            provider=str(merged.get("semantic_embedding_provider", "fastembed")),
            model=str(merged.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5")),
            api_key=api_key if isinstance(api_key, str) else None,
            api_base=api_base if isinstance(api_base, str) else None,
            dimensions=(
                dimensions
                if isinstance(dimensions, int) and not isinstance(dimensions, bool)
                else None
            ),
        )

    async def database_backend(self, scope: EngineScope) -> str:
        config = await self.read_raw_config(scope)
        return str(config.get("database_backend", "sqlite"))

    def workspace_database_settings(self, workspace_id: str) -> dict[str, str]:
        if POSTGRES_ADMIN_URL is None:
            return {"database_backend": "sqlite"}
        parsed = make_url(POSTGRES_ADMIN_URL)
        if parsed.drivername not in {"postgresql", "postgresql+asyncpg"}:
            raise RuntimeError("MEMORA_DATABASE_URL must be a PostgreSQL async URL")
        database = f"basic_memory_{workspace_id.replace('-', '')}"
        return {
            "database_backend": "postgres",
            "database_url": parsed.set(
                database=database, drivername="postgresql+asyncpg"
            ).render_as_string(hide_password=False),
            "database_name": database,
        }

    async def provision_workspace_database(self, workspace_id: str) -> dict[str, str]:
        settings = self.workspace_database_settings(workspace_id)
        if POSTGRES_ADMIN_URL is None:
            return settings
        import asyncpg

        parsed = make_url(POSTGRES_ADMIN_URL).set(drivername="postgresql")
        connection = await asyncpg.connect(parsed.render_as_string(hide_password=False))
        try:
            exists = await connection.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = $1)",
                settings["database_name"],
            )
            if not exists:
                await connection.execute(
                    f'CREATE DATABASE "{settings["database_name"]}"'
                )
        finally:
            await connection.close()
        return settings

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


config_store = BasicMemoryConfigStore()
