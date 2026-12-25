"""Pure domain value objects for the knowledge engine boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from memora.domain.agents import IndexMode


class EngineDeploymentMode(StrEnum):
    ISOLATED = "isolated"
    SHARED = "shared"


@dataclass(frozen=True)
class EngineCapabilities:
    engine_id: str
    display_name: str
    modes: frozenset[EngineDeploymentMode]
    search_modes: frozenset[IndexMode]
    supports_vector_reindex: bool = True
    supports_embedding_check: bool = True
    supports_runtime_restart: bool = True
    supports_managed_upgrades: bool = True
    supports_http_proxy: bool = True


@dataclass(frozen=True)
class EngineScope:
    scope_id: str
    mode: EngineDeploymentMode
    owner_id: str | None = None
    workspace_data_dir: str | None = None


@dataclass(frozen=True)
class VectorStats:
    total: int | None
    ready: int | None
    pending: int | None
    available: bool

    @classmethod
    def known(cls, total: int, ready: int) -> VectorStats:
        return cls(int(total), int(ready), int(total) - int(ready), True)

    @classmethod
    def unknown(cls) -> VectorStats:
        """Report unreadable statistics without ever fabricating zeros."""
        return cls(None, None, None, False)

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "ready": self.ready,
            "pending": self.pending,
            "available": self.available,
        }


@dataclass(frozen=True)
class EngineRuntimeStatus:
    running: bool
    installing: bool = False
    maintenance: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class EngineSearchHit:
    project_id: str
    file_path: str
    score: float | None = None


@dataclass(frozen=True)
class EmbeddingProbeConfig:
    provider: str
    model: str
    api_key: str | None = None
    api_base: str | None = None
    dimensions: int | None = None


@dataclass(frozen=True)
class ProjectIndexSnapshot:
    total_files: int | None
    files_on_disk: int | None
    phase: str | None
    last_indexed_at: str | None
    stages: dict[str, dict[str, object]] = field(default_factory=dict)
    observed_files: dict[str, dict[str, object]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "total_files": self.total_files,
            "files_on_disk": self.files_on_disk,
            "phase": self.phase,
            "last_indexed_at": self.last_indexed_at,
            "stages": self.stages,
            "observed_files": self.observed_files,
        }


@dataclass(frozen=True)
class ProxyResponse:
    status_code: int
    content: bytes
    media_type: str | None
    headers: dict[str, str]


class EngineError(RuntimeError):
    """Base error crossing the knowledge engine boundary."""

    code = "engine_error"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message or self.code)
        self.code = code or type(self).code


class EngineUnavailableError(EngineError):
    code = "engine_unavailable"


class EngineBusyError(EngineError):
    code = "engine_busy"


class EngineMaintenanceError(EngineError):
    code = "engine_maintenance"


class EngineBindingMismatchError(EngineError):
    code = "engine_binding_mismatch"


class EngineUnsupportedCapabilityError(EngineError):
    code = "engine_unsupported_capability"


class EngineSemanticUnavailableError(EngineError):
    code = "engine_semantic_unavailable"


class EngineEmbeddingError(EngineError):
    code = "engine_embedding_error"


class EngineEmbeddingDimensionError(EngineEmbeddingError):
    code = "engine_embedding_dimension_error"


class EngineSettingsInvalidError(EngineError, ValueError):
    code = "engine_settings_invalid"
