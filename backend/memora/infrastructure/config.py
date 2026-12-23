"""Atomic, typed access to a workspace's Basic Memory configuration file."""

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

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


class WorkspaceConfigStore:
    """Read and update one workspace config without blocking the event loop."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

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
        entry = WorkspaceConfigStore._unmanaged_fields(value)
        entry["path"] = str(Path(project.root_path).resolve())
        entry["mode"] = "local"
        return entry

    @staticmethod
    def _merge_entry(value: object, main_root: Path | None) -> dict[str, object]:
        """Keep a shared engine entry, replacing its path when it is known."""
        entry = WorkspaceConfigStore._unmanaged_fields(value)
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


workspace_configs = WorkspaceConfigStore()
