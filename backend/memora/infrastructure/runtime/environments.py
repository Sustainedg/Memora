"""Resolve the active Basic Memory environment and its durable pointer."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import Distribution
from pathlib import Path
from typing import Literal

from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    StoragePathViolation,
)


class RuntimeSelectionInvalid(RuntimeError):
    """The durable engine pointer is present but cannot be trusted."""


class RuntimePointer(BaseModel):
    """The verified active engine environment, written by atomic replacement."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    environment_id: str
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32)
    verified_at: datetime

    @field_validator("environment_id")
    @classmethod
    def canonical_environment_id(cls, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("Invalid environment id") from error


@dataclass(frozen=True)
class RuntimeSelection:
    """The interpreter selected for every engine-side operation."""

    root: Path
    python: Path
    environment_id: str | None
    version: str | None
    legacy: bool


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
    _checked_environment_root(layout, pointer.environment_id)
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


def active_environment(data_root: Path) -> RuntimeSelection:
    """Return the legacy environment when no pointer exists; never guess on bad data."""
    layout = RuntimeEnvironments.for_root(data_root)
    pointer = read_pointer(data_root)
    if pointer is None:
        return RuntimeSelection(
            root=layout.legacy_root,
            python=environment_python(layout.legacy_root),
            environment_id=None,
            version=None,
            legacy=True,
        )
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
    )


def runtime_python(data_root: Path) -> Path:
    """Single interpreter source for API, workers, probes and maintenance."""
    return active_environment(data_root).python


def environment_status(data_root: Path) -> dict[str, object]:
    """Administrator-safe view of the durable engine selection (no paths)."""
    layout = RuntimeEnvironments.for_root(data_root)
    pointer_present = layout.pointer_file.exists() or _is_link(layout.pointer_file)
    try:
        pointer = read_pointer(data_root)
        selection = active_environment(data_root)
    except RuntimeSelectionInvalid:
        return {
            "status": "invalid_pointer",
            "pointer_present": pointer_present,
            "pointer_valid": False,
            "legacy": False,
            "environment_id": None,
            "version": None,
            "installed": False,
            "warning": "活动引擎指针损坏或指向无效环境，已拒绝启动引擎，请检查后切换版本。",
        }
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
        return {
            "status": status,
            "pointer_present": pointer_present,
            "pointer_valid": True,
            "legacy": True,
            "environment_id": None,
            "version": version,
            "installed": installed,
            "warning": warning,
        }
    return {
        "status": "active",
        "pointer_present": pointer is not None,
        "pointer_valid": True,
        "legacy": False,
        "environment_id": selection.environment_id,
        "version": selection.version,
        "installed": selection.python.is_file(),
        "warning": None,
    }


def new_pointer(environment_id: str, version: str) -> RuntimePointer:
    return RuntimePointer(
        environment_id=environment_id,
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
