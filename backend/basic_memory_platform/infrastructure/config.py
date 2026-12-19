"""Atomic, typed access to a workspace's Basic Memory configuration file."""

import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

from basic_memory_platform.infrastructure.runtime.layout import shared_name


class ProjectRegistryEntry(Protocol):
    """Project data needed to maintain Basic Memory's local project map."""

    id: str
    state: str
    memory_project_name: str
    root_path: str
    is_default: bool


class WorkspaceConfigStore:
    """Read and update one workspace config without blocking the event loop."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def read(self, home: Path) -> dict[str, object]:
        return await asyncio.to_thread(self._read, home)

    async def initialize(
        self, home: Path, notes_root: Path, settings: dict[str, str]
    ) -> None:
        async with self._lock:
            await asyncio.to_thread(self._initialize, home, notes_root, settings)

    async def update(
        self,
        home: Path,
        values: dict[str, object],
        remove_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        async with self._lock:
            return await asyncio.to_thread(self._update, home, values, remove_keys)

    async def sync_project_registry(
        self,
        home: Path,
        projects: Sequence[ProjectRegistryEntry],
        *,
        shared: bool = False,
        reset: bool = False,
    ) -> None:
        """Synchronize platform Project entries while preserving other settings."""
        async with self._lock:
            await asyncio.to_thread(
                self._sync_project_registry, home, projects, shared=shared, reset=reset
            )

    def _sync_project_registry(
        self,
        home: Path,
        projects: Sequence[ProjectRegistryEntry],
        *,
        shared: bool = False,
        reset: bool = False,
    ) -> None:
        config = self._read(home)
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

        if shared and reset:
            entries = {"main": {"path": str(home / "notes"), "mode": "local"}}
            config["default_project"] = "main"
        for project in projects:
            name = shared_name(project.id) if shared else project.memory_project_name
            if project.state in {"active", "provisioning"}:
                entries[name] = {
                    "path": str(Path(project.root_path).resolve()),
                    "mode": "local",
                }
            else:
                entries.pop(name, None)
        config["projects"] = entries

        default = next(
            (
                project
                for project in projects
                if project.is_default and project.state in {"active", "provisioning"}
            ),
            None,
        )
        if not shared and default is not None:
            config["default_project"] = default.memory_project_name

        if json.dumps(config) != original:
            self._write(self._config_path(home), config)

    def _read(self, home: Path) -> dict[str, object]:
        config_path = self._config_path(home)
        if not config_path.exists():
            return {}
        value: object = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not all(
            isinstance(key, str) for key in value
        ):
            raise ValueError("Workspace config must be a JSON object")
        return cast(dict[str, object], value)

    def _initialize(
        self, home: Path, notes_root: Path, settings: dict[str, str]
    ) -> None:
        home.mkdir(parents=True, exist_ok=True)
        config_dir = home / "config"
        notes_root.mkdir(parents=True, exist_ok=True)
        config_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            home.chmod(0o700)
            config_dir.chmod(0o700)
            notes_root.chmod(0o700)
        config = dict(settings)
        config.update(
            projects={"main": {"path": str(notes_root.resolve()), "mode": "local"}},
            default_project="main",
        )
        self._write(self._config_path(home), config)

    def _update(
        self,
        home: Path,
        values: dict[str, object],
        remove_keys: tuple[str, ...],
    ) -> dict[str, object]:
        config = self._read(home)
        for key in remove_keys:
            config.pop(key, None)
        config.update(values)
        self._write(self._config_path(home), config)
        return config

    @staticmethod
    def _config_path(home: Path) -> Path:
        return home / "config" / "config.json"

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
