"""Basic Memory engine adapter package."""

from __future__ import annotations

from pathlib import Path

from memora.application.ports.engine import KnowledgeEngine


def build_basic_memory_engine(data_root: Path | None = None) -> KnowledgeEngine:
    """Assemble the Basic Memory implementation of the engine boundary."""
    from memora.domain.engine import EngineCapabilities, EngineDeploymentMode
    from memora.infrastructure.engines.basic_memory.config_store import (
        BasicMemoryConfigStore,
    )
    from memora.infrastructure.engines.basic_memory.indexing_adapter import (
        BasicMemoryIndexingAdapter,
    )
    from memora.infrastructure.engines.basic_memory.proxy_client import (
        BasicMemoryProxyClient,
    )
    from memora.infrastructure.engines.basic_memory.registry_client import (
        BasicMemoryRegistryClient,
    )
    from memora.infrastructure.engines.basic_memory.runtime import (
        BasicMemoryRuntime,
        default_runtime,
    )
    from memora.infrastructure.engines.basic_memory.search_client import (
        BasicMemorySearchClient,
    )
    from memora.infrastructure.runtime.layout import shared_engine

    runtime = default_runtime(data_root)
    if not isinstance(runtime, BasicMemoryRuntime):
        raise TypeError("Default runtime must be a BasicMemoryRuntime")
    config = BasicMemoryConfigStore(data_root)
    registry = BasicMemoryRegistryClient(config, runtime=runtime, data_root=data_root)
    indexing = BasicMemoryIndexingAdapter(runtime, config, data_root=data_root)
    search = BasicMemorySearchClient(
        runtime, registry, data_root=data_root, config=config
    )
    proxy = BasicMemoryProxyClient(runtime, registry, data_root=data_root)
    capabilities = EngineCapabilities(
        engine_id="basic_memory",
        display_name="Basic Memory",
        modes=frozenset({EngineDeploymentMode.ISOLATED, EngineDeploymentMode.SHARED}),
        search_modes=frozenset({"indexed", "vector", "hybrid"}),
    )
    return KnowledgeEngine(
        capabilities=capabilities,
        runtime=runtime,
        registry=registry,
        search=search,
        indexing=indexing,
        config=config,
        proxy=proxy,
        shared_mode_getter=shared_engine,
    )
