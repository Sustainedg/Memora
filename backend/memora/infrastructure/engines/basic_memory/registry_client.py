"""Basic Memory project registration, binding and status protocol adapter."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import httpx

from memora.application.ports.engine import (
    EngineProjectBinding,
    ProjectRegistrationSpec,
)
from memora.domain.engine import (
    EngineBindingMismatchError,
    EngineDeploymentMode,
    EngineScope,
    EngineUnavailableError,
    ProjectIndexSnapshot,
)
from memora.infrastructure.engines.basic_memory import db_inspector, dialect
from memora.infrastructure.engines.basic_memory.config_store import (
    BasicMemoryConfigStore,
)
from memora.infrastructure.engines.basic_memory.runtime import BasicMemoryRuntime
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope


@dataclass(frozen=True)
class _RegistrationEntry:
    id: str
    state: str
    memory_project_name: str
    root_path: str
    is_default: bool


async def sync_registry_at_url(url: object) -> None:
    """Ask the upstream process to reload its project registry."""
    if not isinstance(url, str) or not url:
        raise ValueError("Missing runtime endpoint")
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(dialect.sync_registry_url(url))
            response.raise_for_status()
    except (httpx.HTTPError, OSError) as error:
        raise OSError("Project registration unavailable") from error


async def update_project_path_at_url(
    url: object, external_id: str, target: Path
) -> None:
    """BM config sync alone does not move an existing registration."""
    if not isinstance(url, str) or not url:
        raise ValueError("Missing runtime endpoint")
    if not await asyncio.to_thread(target.is_absolute):
        raise ValueError("Invalid project registration")
    try:
        endpoint = dialect.patch_project_url(url, external_id)
    except (TypeError, ValueError) as error:
        raise ValueError("Invalid project registration") from error
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.patch(endpoint, json={"path": str(target)})
            response.raise_for_status()
    except (httpx.HTTPError, OSError) as error:
        raise OSError("Project path update unavailable") from error


async def project_index_status_at_url(
    url: object, external_id: str
) -> dict[str, object]:
    """Read and normalize one project status snapshot from a running engine."""
    if not isinstance(url, str) or not url:
        raise ValueError("Missing runtime endpoint")
    try:
        endpoint = dialect.project_status_url(url, external_id)
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.get(endpoint)
            response.raise_for_status()
            payload = response.json()
        return dialect.normalize_index_status(payload)
    except (httpx.HTTPError, OSError, ValueError) as error:
        raise OSError("Project index status unavailable") from error


class BasicMemoryRegistryClient:
    """Implement ``ProjectRegistryPort`` over config, read-only DB and HTTP."""

    def __init__(
        self,
        config: BasicMemoryConfigStore,
        *,
        runtime: BasicMemoryRuntime | None = None,
        data_root: Path | None = None,
    ) -> None:
        self._config = config
        self._runtime = runtime
        self._data_root = Path(data_root) if data_root is not None else None

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    def _runtime_port(self):
        if self._runtime is None:
            from memora.infrastructure.engines.basic_memory.runtime import (
                default_runtime,
            )

            self._runtime = default_runtime(self._data_root)
        return self._runtime

    async def initialize_scope(
        self,
        scope: EngineScope,
        initial_root: Path,
        database_settings: dict[str, str],
    ) -> None:
        await self._config.initialize(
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
        entries = [
            _RegistrationEntry(
                id=project.project_id,
                state=project.state,
                memory_project_name=project.engine_key,
                root_path=str(project.root_path),
                is_default=project.is_default,
            )
            for project in projects
        ]
        shared = scope.mode == EngineDeploymentMode.SHARED
        try:
            await self._config.sync_project_registry(
                storage,
                entries,
                shared=shared,
                reset=reset,
                main_root=getattr(storage, "main_root", None) if shared else None,
            )
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registration unavailable") from error

    async def registered_path_keys(self, scope: EngineScope) -> set[str]:
        try:
            config = await self._config.read(self._storage(scope))
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registry read failed") from error
        # An initial publication may not have created a project map yet.
        entries = config.get("projects", {})
        if not isinstance(entries, dict):
            raise EngineUnavailableError("Invalid project registry")
        keys: set[str] = set()
        for value in entries.values():
            path = self._entry_path(value)
            if path is None:
                raise EngineUnavailableError("Invalid project registry entry")
            try:
                keys.add(self.normalize_path_key(path))
            except (OSError, RuntimeError, ValueError) as error:
                raise EngineUnavailableError("Invalid registered path") from error
        return keys

    async def registered_entries_by_path_key(
        self, scope: EngineScope
    ) -> dict[str, str]:
        try:
            config = await self._config.read(self._storage(scope))
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registry read failed") from error
        entries = config.get("projects") if isinstance(config, dict) else None
        if not isinstance(entries, dict):
            raise EngineUnavailableError("Missing or invalid project registry")
        result: dict[str, str] = {}
        for value in entries.values():
            raw = value.get("path") if isinstance(value, dict) else value
            if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
                raise EngineUnavailableError("Invalid project registry entry")
            try:
                result[self.normalize_path_key(raw)] = raw
            except (OSError, RuntimeError, ValueError) as error:
                raise EngineUnavailableError("Invalid registered path") from error
        return result

    @staticmethod
    def _entry_path(value: object) -> Path | None:
        raw = value.get("path") if isinstance(value, dict) else value
        if not isinstance(raw, str) or not raw:
            return None
        path = Path(raw)
        return path if path.is_absolute() else None

    async def _rows(self, scope: EngineScope) -> list[tuple[int, str, str]] | None:
        storage = self._storage(scope)
        try:
            config = await self._config.read(storage)
        except (OSError, ValueError):
            return None
        return await db_inspector.read_project_registry(storage, config)

    @staticmethod
    def _bindings(
        rows: list[tuple[int, str, str]],
    ) -> list[EngineProjectBinding]:
        return [
            EngineProjectBinding(
                external_id=str(external),
                root_path=Path(raw),
                internal_ref=internal,
            )
            for internal, external, raw in rows
            if isinstance(raw, str)
        ]

    async def read_bindings(
        self, scope: EngineScope
    ) -> list[EngineProjectBinding] | None:
        rows = await self._rows(scope)
        if rows is None:
            return None
        return self._bindings(rows)

    @staticmethod
    def _match_bindings(
        rows: list[tuple[int, str, str]], roots: set[Path]
    ) -> dict[Path, EngineProjectBinding]:
        expected = {root.resolve(): root for root in roots}
        matches: dict[Path, EngineProjectBinding] = {}
        for internal, external, raw in rows:
            try:
                root = expected.get(Path(raw).resolve())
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
        rows = await self._rows(scope)
        if rows is None:
            return {}
        return await asyncio.to_thread(self._match_bindings, rows, roots)

    async def sync_registry(self, scope: EngineScope) -> None:
        status = await self._runtime_port().ensure_ready(scope)
        url = self._runtime_port().running_url(scope)
        if not status.running or not isinstance(url, str):
            raise EngineUnavailableError(
                status.reason or "Project registration unavailable"
            )
        try:
            await sync_registry_at_url(url)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project registration unavailable") from error

    async def relocate_project(
        self, scope: EngineScope, external_id: str, target_root: Path
    ) -> None:
        if not await asyncio.to_thread(target_root.is_absolute):
            raise EngineBindingMismatchError("Invalid project registration")
        try:
            dialect.patch_project_url("http://placeholder", external_id)
        except (TypeError, ValueError) as error:
            raise EngineBindingMismatchError("Invalid project registration") from error
        status = await self._runtime_port().ensure_ready(scope)
        url = self._runtime_port().running_url(scope)
        if not status.running or not isinstance(url, str):
            raise EngineUnavailableError("Project path update unavailable")
        try:
            await update_project_path_at_url(url, external_id, target_root)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project path update unavailable") from error

    async def index_status(
        self, scope: EngineScope, external_id: str
    ) -> ProjectIndexSnapshot:
        url = self._runtime_port().running_url(scope)
        if not isinstance(url, str):
            raise EngineUnavailableError("Project index status unavailable")
        try:
            normalized = await project_index_status_at_url(url, external_id)
        except (OSError, ValueError) as error:
            raise EngineUnavailableError("Project index status unavailable") from error
        return ProjectIndexSnapshot(**cast(dict[str, object], normalized))

    def normalize_path_key(self, path: Path | str) -> str:
        return os.path.normcase(str(Path(path).resolve()))
