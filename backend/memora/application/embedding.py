"""Compatibility facade for the engine-owned embedding worker checks."""

from __future__ import annotations

from pathlib import Path

from memora.domain.engine import (
    EmbeddingProbeConfig,
    EngineEmbeddingDimensionError,
    EngineEmbeddingError,
    EngineUnavailableError,
)

EmbeddingRuntimeUnavailable = EngineUnavailableError
EmbeddingCheckFailed = EngineEmbeddingError
DimensionMismatch = EngineEmbeddingDimensionError


class EmbeddingService:
    """Run provider checks through the default knowledge engine adapter."""

    def __init__(self, data_root: Path) -> None:
        self._data_root = data_root

    def _adapter(self):
        from memora.infrastructure.engines.factory import default_engine

        return default_engine(self._data_root).indexing

    async def check(self, storage: object, settings: dict[str, object]) -> None:
        dimensions = settings.get("dimensions")
        probe = EmbeddingProbeConfig(
            provider=str(settings.get("provider", "fastembed")),
            model=str(settings.get("model", "BAAI/bge-small-en-v1.5")),
            api_key=settings.get("api_key")
            if isinstance(settings.get("api_key"), str)
            else None,
            api_base=settings.get("api_base")
            if isinstance(settings.get("api_base"), str)
            else None,
            dimensions=dimensions
            if isinstance(dimensions, int) and not isinstance(dimensions, bool)
            else None,
        )
        await self._adapter().check_storage(storage, probe)

    async def rebuild(self, storage: object, project: str, full: bool) -> None:
        await self._adapter().rebuild_storage(storage, project, full)
