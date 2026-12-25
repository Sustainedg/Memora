"""Basic Memory indexed/vector search adapter behind ``SearchEnginePort``."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import httpx

from memora.application.ports.engine import AuthorizedSearchProject
from memora.domain.agents import IndexMode
from memora.domain.engine import (
    EngineBindingMismatchError,
    EngineScope,
    EngineSearchHit,
    EngineUnavailableError,
)
from memora.infrastructure.engines.basic_memory import db_inspector, dialect
from memora.infrastructure.engines.basic_memory.config_store import (
    BasicMemoryConfigStore,
)
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope


class BasicMemorySearchClient:
    """Resolve authorized project numbering, query upstream and verify results."""

    def __init__(
        self,
        runtime,
        registry=None,
        *,
        data_root: Path | None = None,
        config: BasicMemoryConfigStore | None = None,
    ) -> None:
        self._runtime = runtime
        self._registry = registry
        self._data_root = Path(data_root) if data_root is not None else None
        self._config = config or BasicMemoryConfigStore(self._data_root)

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    @staticmethod
    def _match_targets(
        rows: list[tuple[int, str, str]],
        targets: Sequence[AuthorizedSearchProject],
    ) -> dict[int, AuthorizedSearchProject]:
        by_root: dict[Path, list[tuple[int, str]]] = {}
        for internal, external, raw in rows:
            if not isinstance(raw, str):
                continue
            try:
                root = Path(raw).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            by_root.setdefault(root, []).append((internal, str(external)))
        resolved: dict[int, AuthorizedSearchProject] = {}
        for target in targets:
            if not target.external_id:
                raise EngineBindingMismatchError("Search target is not bound")
            try:
                key = target.root_path.resolve()
            except (OSError, RuntimeError, ValueError) as error:
                raise EngineBindingMismatchError(
                    "Search target is not bound"
                ) from error
            matches = by_root.get(key, [])
            if len(matches) != 1:
                raise EngineBindingMismatchError("Search target binding missing")
            internal, external = matches[0]
            if (
                type(internal) is not int
                or internal <= 0
                or external != target.external_id
            ):
                raise EngineBindingMismatchError("Search target binding mismatch")
            if internal in resolved:
                raise EngineBindingMismatchError("Duplicate internal project identity")
            resolved[internal] = target
        return resolved

    async def _resolve_targets(
        self,
        scope: EngineScope,
        targets: Sequence[AuthorizedSearchProject],
    ) -> dict[int, AuthorizedSearchProject]:
        if not targets:
            raise EngineBindingMismatchError("No authorized search targets")
        storage = self._storage(scope)
        try:
            config = await self._config.read_raw_config(scope)
        except (OSError, ValueError) as error:
            raise EngineBindingMismatchError("Project registry unavailable") from error
        rows = await db_inspector.read_project_registry(storage, config)
        if rows is None:
            raise EngineBindingMismatchError("Project registry unavailable")
        return await asyncio.to_thread(self._match_targets, rows, targets)

    async def search(
        self,
        scope: EngineScope,
        targets: Sequence[AuthorizedSearchProject],
        query: str,
        mode: IndexMode,
        *,
        multi_project: bool,
    ) -> list[EngineSearchHit]:
        resolved = await self._resolve_targets(scope, targets)
        status = await self._runtime.ensure_ready(scope)
        url = self._runtime.running_url(scope)
        if not status.running or not isinstance(url, str):
            raise EngineUnavailableError(status.reason or "Basic Memory is unavailable")
        if multi_project:
            endpoint = dialect.search_scoped_url(url)
            payload = dialect.search_payload(query, mode, list(resolved))
        else:
            if len(targets) != 1:
                raise EngineBindingMismatchError(
                    "Single project search requires one target"
                )
            endpoint = dialect.search_project_url(url, targets[0].external_id)
            payload = dialect.search_payload(query, mode)
        try:
            async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
                response = await client.request(
                    dialect.SEARCH_HTTP_METHOD, endpoint, json=payload
                )
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, OSError) as error:
            raise EngineUnavailableError("Basic Memory search unavailable") from error
        except ValueError as error:
            raise EngineUnavailableError("Invalid search response") from error
        try:
            rows = dialect.parse_search_results(data)
        except ValueError as error:
            raise EngineUnavailableError("Invalid search response") from error
        if multi_project:
            return self._parse_scoped(rows, resolved)
        return self._parse_single(rows, targets[0])

    @staticmethod
    def _score(value: object) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def _parse_scoped(
        self,
        rows: list[dict[str, object]],
        resolved: dict[int, AuthorizedSearchProject],
    ) -> list[EngineSearchHit]:
        hits: dict[tuple[str, str], EngineSearchHit] = {}
        for row in rows:
            key = row.get("project_id")
            if type(key) is not int or key not in resolved:
                raise EngineBindingMismatchError("Search result identity mismatch")
            target = resolved[key]
            if row.get("project_external_id") != target.external_id:
                raise EngineBindingMismatchError("Search result identity mismatch")
            path = row.get("file_path")
            if not isinstance(path, str):
                raise EngineBindingMismatchError("Search result identity mismatch")
            identity = (target.project_id, path)
            if identity not in hits:
                hits[identity] = EngineSearchHit(
                    project_id=target.project_id,
                    file_path=path,
                    score=self._score(row.get("score")),
                )
        return list(hits.values())

    def _parse_single(
        self, rows: list[dict[str, object]], target: AuthorizedSearchProject
    ) -> list[EngineSearchHit]:
        hits: dict[tuple[str, str], EngineSearchHit] = {}
        for row in rows:
            if row.get("project_external_id") != target.external_id:
                raise EngineBindingMismatchError("Search result identity mismatch")
            internal = row.get("project_id")
            if internal is not None and type(internal) is not int:
                raise EngineBindingMismatchError("Search result identity mismatch")
            path = row.get("file_path")
            if not isinstance(path, str):
                raise EngineBindingMismatchError("Search result identity mismatch")
            identity = (target.project_id, path)
            if identity not in hits:
                hits[identity] = EngineSearchHit(
                    project_id=target.project_id,
                    file_path=path,
                    score=self._score(row.get("score")),
                )
        return list(hits.values())
