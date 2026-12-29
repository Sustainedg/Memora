"""Resolve the active Basic Memory environment and its durable pointer."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import Distribution
from pathlib import Path
from typing import Literal

from packaging.version import Version
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from memora.infrastructure import environment
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    StoragePathViolation,
)

logger = logging.getLogger(__name__)

#: The single Basic Memory release this platform release is built and tested
#: with. Administrators never choose a different version from PyPI.
PINNED_ENGINE_VERSION = "1.1.0"


def pinned_engine_version() -> str:
    """The platform-pinned Basic Memory version."""
    return PINNED_ENGINE_VERSION


class RuntimeSelectionInvalid(RuntimeError):
    """The durable engine pointer is present but cannot be trusted."""


class RuntimePointer(BaseModel):
    """The verified active engine environment, written by atomic replacement."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    source: Literal["managed", "bundled"] = "managed"
    environment_id: str | None = None
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32)
    verified_at: datetime

    @field_validator("environment_id")
    @classmethod
    def canonical_environment_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("Invalid environment id") from error

    @model_validator(mode="after")
    def source_matches_environment_id(self) -> RuntimePointer:
        if self.source == "managed" and self.environment_id is None:
            raise ValueError("Managed engine pointer requires an environment id")
        if self.source == "bundled" and self.environment_id is not None:
            raise ValueError("Bundled engine pointer cannot carry an environment id")
        return self


@dataclass(frozen=True)
class RuntimeSelection:
    """The interpreter selected for every engine-side operation."""

    root: Path
    python: Path
    environment_id: str | None
    version: str | None
    legacy: bool
    bundled: bool = False


def environment_python(root: Path) -> Path:
    """The interpreter inside one environment directory (never moved)."""
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def sites(env: Path) -> list[Path]:
    """The site-packages directories of one environment, on any platform."""
    if os.name == "nt":
        return [env / "Lib" / "site-packages"]
    return list((env / "lib").glob("python*/site-packages"))


def environment_version(env_root: Path) -> str | None:
    """Read dist-info without starting pip or decoding localized console text."""
    versions: set[Version] = set()
    for site in sites(env_root):
        for dist in site.glob("basic_memory-*.dist-info"):
            try:
                metadata = Distribution.at(dist).metadata
                if metadata.get("Name", "").lower().replace("_", "-") == "basic-memory":
                    versions.add(Version(metadata.get("Version", "")))
            except (OSError, ValueError):
                continue
    return str(max(versions)) if versions else None


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def _checked_environment_root(layout: RuntimeEnvironments, environment_id: str) -> Path:
    if _is_link(layout.environments_root) or not layout.environments_root.is_dir():
        raise RuntimeSelectionInvalid("Engine environments directory is invalid")
    try:
        root = layout.environment_root(environment_id)
    except (StoragePathViolation, ValueError) as error:
        raise RuntimeSelectionInvalid("Invalid engine environment id") from error
    if _is_link(root) or not root.is_dir():
        raise RuntimeSelectionInvalid("Engine environment is missing")
    if root.parent != layout.environments_root:
        raise RuntimeSelectionInvalid("Engine environment is outside its root")
    python = environment_python(root)
    # ``venv`` creates ``bin/python`` as a symlink (to the sibling ``python3.x``
    # and then to the base interpreter), so the interpreter link is legitimate.
    # Only its directory must stay a real directory: a linked ``bin`` or
    # ``Scripts`` would let the environment point outside its own root.
    if _is_link(python.parent) or not python.parent.is_dir():
        raise RuntimeSelectionInvalid("Engine interpreter is missing")
    if not python.is_file():
        raise RuntimeSelectionInvalid("Engine interpreter is missing")
    return root


def _bundled_warning(reason: str) -> None:
    logger.warning("内置 Basic Memory 引擎目录无效（%s）", reason)


def bundled_environment(data_root: Path | None = None) -> RuntimeSelection | None:
    """Resolve the read-only engine bundled into the container image.

    ``MEMORA_BUNDLED_ENGINE_DIR`` must be an absolute, non-linked directory
    outside the managed user data. Any violation is ignored with a warning so a
    misconfigured container falls back to the managed installation flow instead
    of crashing at import time.
    """
    raw = environment.get("BUNDLED_ENGINE_DIR")
    if not raw or not raw.strip():
        return None
    configured = Path(raw.strip())
    if not configured.is_absolute():
        _bundled_warning("not_absolute")
        return None
    if _is_link(configured):
        _bundled_warning("linked_root")
        return None
    try:
        if not configured.exists() or not configured.is_dir():
            _bundled_warning("not_directory")
            return None
        resolved = configured.resolve()
        if data_root is not None:
            layout = RuntimeEnvironments.for_root(data_root)
            users = layout.users_directory.resolve(strict=False)
            if resolved == users or resolved.is_relative_to(users):
                _bundled_warning("inside_user_data")
                return None
    except (OSError, StoragePathViolation):
        _bundled_warning("unreadable")
        return None
    python = environment_python(resolved)
    if _is_link(python.parent) or not python.parent.is_dir():
        _bundled_warning("linked_interpreter_directory")
        return None
    if not python.is_file():
        _bundled_warning("missing_interpreter")
        return None
    version = environment_version(resolved)
    if not version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        _bundled_warning("missing_version")
        return None
    return RuntimeSelection(
        root=resolved,
        python=python,
        environment_id=None,
        version=version,
        legacy=False,
        bundled=True,
    )


def read_pointer(data_root: Path) -> RuntimePointer | None:
    """Read and structurally validate the active pointer; absent means legacy."""
    layout = RuntimeEnvironments.for_root(data_root)
    pointer_path = layout.pointer_file
    if not pointer_path.exists() and not _is_link(pointer_path):
        return None
    if _is_link(pointer_path) or not pointer_path.is_file():
        raise RuntimeSelectionInvalid("Engine pointer is invalid")
    try:
        pointer = RuntimePointer.model_validate_json(pointer_path.read_bytes())
    except (OSError, ValueError, ValidationError) as error:
        raise RuntimeSelectionInvalid("Engine pointer is invalid") from error
    if pointer.source == "managed":
        assert pointer.environment_id is not None
        root = _checked_environment_root(layout, pointer.environment_id)
        if environment_version(root) != pointer.version:
            raise RuntimeSelectionInvalid("Engine environment version does not match")
    return pointer


def _atomic_private_write(path: Path, payload: str) -> None:
    if path.exists() and (_is_link(path) or not path.is_file()):
        raise RuntimeSelectionInvalid("Engine pointer is invalid")
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(path)
        if os.name != "nt":
            path.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)


def write_pointer(data_root: Path, pointer: RuntimePointer) -> None:
    """Atomically persist a verified environment id and version."""
    layout = RuntimeEnvironments.for_root(data_root)
    if pointer.source == "bundled":
        bundled = bundled_environment(layout.data_root)
        if bundled is None or bundled.version != pointer.version:
            raise RuntimeSelectionInvalid("Bundled engine environment does not match")
    else:
        assert pointer.environment_id is not None
        root = _checked_environment_root(layout, pointer.environment_id)
        installed = environment_version(root)
        if installed != pointer.version:
            raise RuntimeSelectionInvalid("Engine environment version does not match")
    pointer_path = layout.pointer_file
    if pointer_path.exists() and (_is_link(pointer_path) or not pointer_path.is_file()):
        raise RuntimeSelectionInvalid("Engine pointer is invalid")
    _atomic_private_write(
        pointer_path,
        json.dumps(pointer.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        + "\n",
    )


def _missing_bundled_selection(layout: RuntimeEnvironments) -> RuntimeSelection:
    """A selection that is never runnable, used when bundled data disappeared."""
    root = layout.environments_root
    return RuntimeSelection(
        root=root,
        python=environment_python(root),
        environment_id=None,
        version=None,
        legacy=True,
        bundled=False,
    )


def _bundled_selection_for_pointer(
    data_root: Path, pointer: RuntimePointer
) -> RuntimeSelection:
    bundled = bundled_environment(data_root)
    if bundled is None or not bundled.version:
        return _missing_bundled_selection(RuntimeEnvironments.for_root(data_root))
    bundled_ver = Version(bundled.version)
    pointer_ver = Version(pointer.version)
    if bundled.version == pointer.version or (
        bundled.version == PINNED_ENGINE_VERSION and bundled_ver >= pointer_ver
    ):
        return bundled
    # An image carrying an older or unpinned bundled engine cannot satisfy the
    # pointer; treat it as missing so the startup sync can install the pinned
    # version into the managed area instead of locking out or running an
    # unverified release.
    return _missing_bundled_selection(RuntimeEnvironments.for_root(data_root))


def active_environment(data_root: Path) -> RuntimeSelection:
    """Return the legacy environment when no pointer exists; never guess on bad data."""
    layout = RuntimeEnvironments.for_root(data_root)
    pointer = read_pointer(data_root)
    if pointer is None:
        legacy_python = environment_python(layout.legacy_root)
        if not legacy_python.is_file():
            bundled = bundled_environment(layout.data_root)
            if (
                bundled is not None
                and bundled.version
                and Version(bundled.version) <= Version(PINNED_ENGINE_VERSION)
            ):
                return bundled
        return RuntimeSelection(
            root=layout.legacy_root,
            python=legacy_python,
            environment_id=None,
            version=None,
            legacy=True,
        )
    if pointer.source == "bundled":
        return _bundled_selection_for_pointer(layout.data_root, pointer)
    assert pointer.environment_id is not None
    root = _checked_environment_root(layout, pointer.environment_id)
    installed = environment_version(root)
    if installed != pointer.version:
        raise RuntimeSelectionInvalid("Engine environment version does not match")
    return RuntimeSelection(
        root=root,
        python=environment_python(root),
        environment_id=pointer.environment_id,
        version=pointer.version,
        legacy=False,
        bundled=False,
    )


def runtime_python(data_root: Path) -> Path:
    """Single interpreter source for API, workers, probes and maintenance."""
    return active_environment(data_root).python


def environment_status(data_root: Path) -> dict[str, object]:
    """Administrator-safe view of the durable engine selection (no paths)."""
    layout = RuntimeEnvironments.for_root(data_root)
    pointer_present = layout.pointer_file.exists() or _is_link(layout.pointer_file)
    pinned = PINNED_ENGINE_VERSION

    def with_pinned(
        payload: dict[str, object], *, version: str | None, invalid: bool = False
    ) -> dict[str, object]:
        payload.setdefault("bundled", False)
        payload["pinned_version"] = pinned
        payload["sync_required"] = bool(not invalid and version != pinned)
        return payload

    try:
        pointer = read_pointer(data_root)
        selection = active_environment(data_root)
    except RuntimeSelectionInvalid:
        return with_pinned(
            {
                "status": "invalid_pointer",
                "pointer_present": pointer_present,
                "pointer_valid": False,
                "legacy": False,
                "environment_id": None,
                "version": None,
                "installed": False,
                "warning": "活动引擎指针损坏或指向无效环境，已拒绝启动引擎，请检查后切换版本。",
            },
            version=None,
            invalid=True,
        )
    if pointer is not None and pointer.source == "bundled" and not selection.bundled:
        return with_pinned(
            {
                "status": "missing",
                "pointer_present": True,
                "pointer_valid": True,
                "legacy": False,
                "environment_id": None,
                "version": None,
                "installed": False,
                "warning": None,
            },
            version=None,
        )
    if selection.legacy:
        installed = selection.python.is_file()
        version = environment_version(selection.root) if installed else None
        if installed and version:
            status = "legacy"
            warning = None
        elif installed:
            status = "invalid_environment"
            warning = "兼容引擎环境无法读取版本，已拒绝启动引擎。"
        else:
            status = "missing"
            warning = None
        return with_pinned(
            {
                "status": status,
                "pointer_present": pointer_present,
                "pointer_valid": True,
                "legacy": True,
                "environment_id": None,
                "version": version,
                "installed": installed,
                "warning": warning,
            },
            version=version,
        )
    if selection.bundled:
        return with_pinned(
            {
                "status": "bundled",
                "pointer_present": pointer is not None,
                "pointer_valid": True,
                "legacy": False,
                "bundled": True,
                "environment_id": None,
                "version": selection.version,
                "installed": selection.python.is_file(),
                "warning": None,
            },
            version=selection.version,
        )
    return with_pinned(
        {
            "status": "active",
            "pointer_present": pointer is not None,
            "pointer_valid": True,
            "legacy": False,
            "environment_id": selection.environment_id,
            "version": selection.version,
            "installed": selection.python.is_file(),
            "warning": None,
        },
        version=selection.version,
    )


def new_pointer(environment_id: str, version: str) -> RuntimePointer:
    return RuntimePointer(
        source="managed",
        environment_id=environment_id,
        version=version,
        verified_at=datetime.now(UTC),
    )


def new_bundled_pointer(version: str) -> RuntimePointer:
    return RuntimePointer(
        source="bundled",
        environment_id=None,
        version=version,
        verified_at=datetime.now(UTC),
    )


def remove_environment(data_root: Path, environment_id: str) -> None:
    """Remove a candidate environment this platform created and never activated."""
    layout = RuntimeEnvironments.for_root(data_root)
    root = layout.environment_root(environment_id)
    if root.parent != layout.environments_root:
        raise StoragePathViolation("Engine environment is outside its root")
    if _is_link(root):
        raise StoragePathViolation("Engine environment is a link")
    shutil.rmtree(root, ignore_errors=True)
