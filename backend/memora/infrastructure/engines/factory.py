"""Composition root for the knowledge engine boundary."""

from __future__ import annotations

from pathlib import Path

from memora.application.ports.engine import KnowledgeEngine
from memora.infrastructure.engines.fake import FakeEngine

_DEFAULT_ENGINES: dict[Path | None, KnowledgeEngine] = {}


def build_engine(data_root: Path | None = None) -> KnowledgeEngine:
    """Build the active engine implementation for one deployment root."""
    from memora.infrastructure.engines.basic_memory import build_basic_memory_engine

    return build_basic_memory_engine(data_root)


def default_engine(data_root: Path | None = None) -> KnowledgeEngine:
    """Return the process-wide default engine for one deployment root."""
    if data_root is None:
        from memora.settings import DATA_ROOT

        key: Path | None = Path(DATA_ROOT)
    else:
        key = Path(data_root)
    engine = _DEFAULT_ENGINES.get(key)
    if engine is None:
        engine = build_engine(key)
        _DEFAULT_ENGINES[key] = engine
    return engine


def bind_engine(engine: KnowledgeEngine, data_root: Path | None = None) -> None:
    """Bind an already assembled engine (for example a FakeEngine) by root."""
    _DEFAULT_ENGINES[Path(data_root) if data_root is not None else None] = engine


def reset_default_engines() -> None:
    _DEFAULT_ENGINES.clear()


def fake_engine(**kwargs: object) -> FakeEngine:
    """Convenience factory for tests and isolated wiring."""
    return FakeEngine(**kwargs)  # type: ignore[arg-type]


def bind_runtime(runtime: object):
    from memora.infrastructure.engines.basic_memory.runtime import (
        bind_runtime as bind,
    )

    return bind(runtime)
