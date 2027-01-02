"""Basic Memory indexing adapter: worker scheduling and vector statistics."""

from __future__ import annotations

import asyncio
from pathlib import Path

from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineEmbeddingDimensionError,
    EngineEmbeddingError,
    EngineScope,
    EngineUnavailableError,
    VectorStats,
)
from memora.infrastructure.engines.basic_memory import db_inspector, dialect
from memora.infrastructure.engines.basic_memory.config_store import (
    BasicMemoryConfigStore,
)
from memora.infrastructure.engines.basic_memory.runtime import BasicMemoryRuntime
from memora.infrastructure.engines.basic_memory.storage import storage_for_scope
from memora.infrastructure.project_storage import prepare_engine_paths
from memora.infrastructure.runtime.environments import RuntimeSelectionInvalid
from memora.infrastructure.runtime.packages import runtime_python

_MAX_WORKER_OUTPUT = 65_536
_WORKER = Path(__file__).with_name("worker.py")


class BasicMemoryIndexingAdapter:
    """Implement ``IndexingPort`` for one Basic Memory deployment."""

    def __init__(
        self,
        runtime,
        config: BasicMemoryConfigStore,
        *,
        data_root: Path | None = None,
    ) -> None:
        self._runtime = runtime
        self._config = config
        self._data_root = Path(data_root) if data_root is not None else None

    def _storage(self, scope: EngineScope):
        return storage_for_scope(scope, self._data_root)

    def _resolved_data_root(self) -> Path:
        if self._data_root is not None:
            return self._data_root
        from memora.settings import DATA_ROOT

        return DATA_ROOT

    async def _python(self) -> Path:
        resolver = getattr(self._runtime, "runtime_python", runtime_python)
        try:
            python = await asyncio.to_thread(resolver, self._resolved_data_root())
        except (RuntimeSelectionInvalid, OSError) as error:
            raise EngineUnavailableError(
                "Basic Memory runtime is unavailable"
            ) from error
        if not await asyncio.to_thread(python.exists):
            raise EngineUnavailableError("Basic Memory runtime is unavailable")
        return python

    async def vector_stats(
        self, scope: EngineScope, external_id: str | None
    ) -> VectorStats:
        if not external_id:
            return VectorStats.unknown()
        storage = self._storage(scope)
        try:
            config = await self._config.read_raw_config(scope)
        except (OSError, ValueError):
            config = {}
        return await db_inspector.vector_stats(storage, config, external_id)

    async def check_embedding(
        self, scope: EngineScope, config: EmbeddingProbeConfig
    ) -> None:
        await self.check_storage(self._storage(scope), config)

    async def check_storage(
        self, storage: object, config: EmbeddingProbeConfig
    ) -> None:
        python = await self._python()
        await asyncio.to_thread(prepare_engine_paths, storage)  # type: ignore[arg-type]
        environment = BasicMemoryRuntime.workspace_environment(storage)  # type: ignore[arg-type]
        process = await asyncio.create_subprocess_exec(
            str(python),
            str(_WORKER),
            str(storage.users_dir),  # type: ignore[attr-defined]
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
            cwd=str(storage.runtime_dir),  # type: ignore[attr-defined]
        )
        request = {
            "action": "test",
            "provider": config.provider,
            "model": config.model,
            "dimensions": config.dimensions,
            "api_key": config.api_key,
            "api_base": config.api_base,
        }
        import json

        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(json.dumps(request).encode()), timeout=120
            )
        except asyncio.CancelledError:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
            raise
        except TimeoutError as error:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
            raise TimeoutError from error
        if process.returncode == dialect.REINDEX_DIMENSION_MISMATCH_EXIT:
            raise EngineEmbeddingDimensionError("Embedding dimension mismatch")
        if process.returncode or not stdout or len(stdout) > _MAX_WORKER_OUTPUT:
            raise EngineEmbeddingError("Embedding provider check failed")

    async def reindex_project(
        self, scope: EngineScope, engine_key: str, *, full: bool
    ) -> None:
        await self.rebuild_storage(self._storage(scope), engine_key, full)

    async def rebuild_storage(self, storage: object, project: str, full: bool) -> None:
        import json

        python = await self._python()
        await asyncio.to_thread(prepare_engine_paths, storage)  # type: ignore[arg-type]
        environment = BasicMemoryRuntime.workspace_environment(storage)  # type: ignore[arg-type]
        process = await asyncio.create_subprocess_exec(
            str(python),
            str(_WORKER),
            str(storage.users_dir),  # type: ignore[attr-defined]
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
            cwd=str(storage.runtime_dir),  # type: ignore[attr-defined]
        )
        try:
            payload = {"action": "index", "project": project, "full": full}
            await asyncio.wait_for(
                process.communicate(json.dumps(payload).encode()), timeout=3600
            )
        finally:
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)
        if process.returncode:
            raise EngineEmbeddingError("Embedding provider check failed")
