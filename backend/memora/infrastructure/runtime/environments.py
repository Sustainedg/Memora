"""Resolve the active Basic Memory environment and its durable pointer."""

from __future__ import annotations

import asyncio
import concurrent.futures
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

import asyncpg
from packaging.version import Version
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from memora.infrastructure import environment
from memora.infrastructure.deployment import load_config, read_deployment
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    SharedEngineStorage,
    StoragePathViolation,
    UserStorage,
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


def serialize_pointer(pointer: RuntimePointer) -> bytes:
    """Exact bytes persisted by write_pointer for task-level evidence."""
    return (
        json.dumps(pointer.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        + "\n"
    ).encode("utf-8")


def _atomic_private_write(path: Path, payload: bytes) -> None:
    if path.exists() and (_is_link(path) or not path.is_file()):
        raise RuntimeSelectionInvalid("Engine pointer is invalid")
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as handle:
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
    _atomic_private_write(pointer_path, serialize_pointer(pointer))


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
        payload: dict[str, object],
        *,
        version: str | None,
        invalid: bool = False,
        pointer_version: str | None = None,
    ) -> dict[str, object]:
        payload.setdefault("bundled", False)
        payload["pinned_version"] = pinned
        payload["pointer_version"] = pointer_version
        incompatible = False
        if not invalid:
            for candidate in (version, pointer_version):
                if candidate is None:
                    continue
                try:
                    if Version(candidate) > Version(pinned):
                        incompatible = True
                        break
                except ValueError:
                    continue
        payload["version_incompatible"] = incompatible
        if incompatible and not payload.get("warning"):
            if version is not None:
                payload["warning"] = (
                    "活动引擎版本高于平台锁定版本，未自动降级，请确认平台与引擎版本兼容。"
                )
            else:
                payload["warning"] = (
                    "持久指针记录的引擎版本高于平台锁定版本，已拒绝自动同步和降级，"
                    "请恢复旧镜像或备份并确认版本兼容性。"
                )
        payload["sync_required"] = bool(
            not invalid and not incompatible and version != pinned
        )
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
                "warning": "活动引擎指针损坏或指向无效环境，已拒绝启动引擎，请恢复兼容的镜像或备份并联系部署维护人员。",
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
            pointer_version=pointer.version,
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
            pointer_version=pointer.version if pointer is not None else None,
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
            pointer_version=pointer.version if pointer is not None else None,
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
        pointer_version=pointer.version if pointer is not None else None,
    )


def selection_exceeds_target(data_root: Path, target: str) -> bool:
    """Whether the durable pointer or runnable selection is newer than target."""
    pointer = read_pointer(data_root)
    versions: list[str] = []
    if pointer is not None:
        versions.append(pointer.version)
    selection = active_environment(data_root)
    version = selection.version
    if version is None and selection.python.is_file():
        version = environment_version(selection.root)
    if version is not None:
        versions.append(version)
    target_version = Version(target)
    for value in versions:
        try:
            if Version(value) > target_version:
                return True
        except ValueError:
            continue
    return False


def _proof_warning(reason: str) -> None:
    logger.warning("首次安装证明无效（%s）", reason)


def _read_bounded(path: Path, limit: int) -> bytes | None:
    try:
        with path.open("rb") as handle:
            payload = handle.read(limit + 1)
    except OSError:
        return None
    return payload if len(payload) <= limit else None


def _valid_provision_journal_payload(path: Path) -> dict | None:
    if _is_link(path) or not path.is_file():
        return None
    raw = _read_bounded(path, 4096)
    if raw is None:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    name = payload.get("name")
    target = payload.get("target")
    oid = payload.get("oid")
    if not isinstance(name, str) or not re.fullmatch(r"memora_[a-f0-9]{32}", name):
        return None
    if isinstance(oid, bool) or not isinstance(oid, int) or oid <= 0:
        return None
    if not isinstance(target, str) or not target:
        return None
    return payload


def _first_install_proof_precheck(
    data_root: Path,
) -> tuple[URL, URL, int] | None:
    """Verify deploy/config/provision files agree before any network probe."""
    layout = RuntimeEnvironments.for_root(data_root)
    journal = layout.provision_journal
    if _is_link(journal) or not journal.is_file():
        return None
    raw = _read_bounded(journal, 4096)
    if raw is None:
        _proof_warning("journal_too_large_or_unreadable")
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        _proof_warning("journal_invalid_encoding_or_json")
        return None
    if not isinstance(payload, dict):
        _proof_warning("journal_not_object")
        return None
    name = payload.get("name")
    target = payload.get("target")
    oid = payload.get("oid")
    if not isinstance(name, str) or not re.fullmatch(r"memora_[a-f0-9]{32}", name):
        _proof_warning("journal_invalid_name")
        return None
    if isinstance(oid, bool) or not isinstance(oid, int) or oid <= 0:
        _proof_warning("journal_invalid_oid")
        return None
    if not isinstance(target, str) or not target:
        _proof_warning("journal_invalid_target")
        return None
    deployment = layout.deployment_file
    if _is_link(deployment) or not deployment.is_file():
        return None
    try:
        saved = read_deployment(deployment)
    except (RuntimeError, ValueError, OSError):
        _proof_warning("deployment_invalid")
        return None
    if not saved.database_url:
        return None
    try:
        platform_url = make_url(saved.database_url)
    except (ValueError, TypeError, ArgumentError):
        _proof_warning("platform_url_invalid")
        return None
    if platform_url.get_backend_name() != "postgresql":
        return None
    if target != platform_url.render_as_string(hide_password=True):
        _proof_warning("target_mismatch")
        return None
    shared = SharedEngineStorage.for_root(data_root)
    config_file = shared.config_file
    if _is_link(config_file) or not config_file.is_file():
        return None
    raw_config = _read_bounded(config_file, 1024 * 1024)
    if raw_config is None:
        _proof_warning("engine_config_unreadable")
        return None
    try:
        config = json.loads(raw_config.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        _proof_warning("engine_config_invalid")
        return None
    if not isinstance(config, dict) or config.get("database_backend") != "postgres":
        return None
    engine_database_url = config.get("database_url")
    if not isinstance(engine_database_url, str):
        return None
    try:
        engine_url = make_url(engine_database_url)
    except (ValueError, TypeError, ArgumentError):
        _proof_warning("engine_url_invalid")
        return None
    if engine_url.get_backend_name() != "postgresql":
        return None
    if engine_url.database != "basic_memory_shared":
        _proof_warning("engine_database_mismatch")
        return None
    if (
        engine_url.host,
        engine_url.port,
        engine_url.username,
        engine_url.password,
    ) != (
        platform_url.host,
        platform_url.port,
        platform_url.username,
        platform_url.password,
    ):
        _proof_warning("engine_connection_mismatch")
        return None
    return platform_url, engine_url, oid


async def _verify_first_install_database_async(
    platform_url: URL, engine_url: URL, oid: int
) -> bool:
    def connect_args(url: URL, database: str) -> dict[str, object]:
        return {
            "host": url.host or "localhost",
            "port": url.port or 5432,
            "user": url.username,
            "password": url.password,
            "database": database,
            "timeout": 5,
            "command_timeout": 5,
        }

    try:
        async with asyncio.timeout(10):
            platform = await asyncpg.connect(
                **connect_args(platform_url, platform_url.database or "postgres")
            )
            try:
                row = await platform.fetchrow(
                    "SELECT oid, datdba = (SELECT oid FROM pg_roles "
                    "WHERE rolname = current_user) AS owned "
                    "FROM pg_database WHERE datname = $1",
                    engine_url.database,
                )
                if row is None or not row["owned"] or int(row["oid"]) != oid:
                    return False
            finally:
                await platform.close(timeout=5)
            engine = await asyncpg.connect(
                **connect_args(engine_url, engine_url.database or "postgres")
            )
            try:
                relations = await engine.fetchval(
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname NOT LIKE 'pg\\_%' "
                    "AND n.nspname <> 'information_schema' "
                    "AND c.relkind IN ('r','p','v','m','S','f')"
                )
                schemas = await engine.fetchval(
                    "SELECT count(*) FROM pg_namespace "
                    "WHERE nspname NOT LIKE 'pg\\_%' "
                    "AND nspname <> 'information_schema' AND nspname <> 'public'"
                )
                return not relations and not schemas
            finally:
                await engine.close(timeout=5)
    except (
        OSError,
        TimeoutError,
        ValueError,
        TypeError,
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
    ):
        return False


def _verify_first_install_database(
    platform_url: URL, engine_url: URL, oid: int
) -> bool:
    """Bounded network check of the actual engine database OID/owner/state."""

    async def run() -> bool:
        return await _verify_first_install_database_async(platform_url, engine_url, oid)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return bool(pool.submit(asyncio.run, run()).result())


def first_install_proof(data_root: Path) -> bool:
    """Whether this deployment proves the wizard created a fresh empty engine DB."""
    precheck = _first_install_proof_precheck(data_root)
    if precheck is None:
        return False
    platform_url, engine_url, oid = precheck
    verified = _verify_first_install_database(platform_url, engine_url, oid)
    if not verified:
        _proof_warning("database_verification_failed")
    return verified


def deployment_uses_postgres(data_root: Path) -> bool:
    """Whether the deployment is configured for a PostgreSQL platform/engine DB."""
    layout = RuntimeEnvironments.for_root(data_root)
    deployment = layout.deployment_file
    if deployment.exists() or _is_link(deployment):
        if _is_link(deployment) or not deployment.is_file():
            return True
        try:
            saved = read_deployment(deployment)
        except (RuntimeError, ValueError, OSError):
            return True
        if not saved.database_url:
            return False
        try:
            return make_url(saved.database_url).get_backend_name() == "postgresql"
        except (ValueError, TypeError, ArgumentError):
            return True
    try:
        config = load_config(data_root)
    except (RuntimeError, ValueError, OSError):
        return True
    if config is None:
        return False
    try:
        return make_url(config.database_url).get_backend_name() == "postgresql"
    except (ValueError, TypeError, ArgumentError):
        return True


def database_configuration_parseable(
    data_root: Path, storages: list[UserStorage | SharedEngineStorage]
) -> bool:
    """Whether the trusted deployment and engine database URLs can be parsed."""
    layout = RuntimeEnvironments.for_root(data_root)
    deployment = layout.deployment_file
    if deployment.exists() or _is_link(deployment):
        if _is_link(deployment) or not deployment.is_file():
            return False
        try:
            saved = read_deployment(deployment)
        except (RuntimeError, ValueError, OSError):
            return False
        if saved.database_url:
            try:
                make_url(saved.database_url)
            except (ValueError, TypeError, ArgumentError):
                return False
    else:
        try:
            config = load_config(data_root)
        except (RuntimeError, ValueError, OSError):
            return False
        if config is not None:
            try:
                make_url(config.database_url)
            except (ValueError, TypeError, ArgumentError):
                return False
    for storage in storages:
        config_file = storage.config_file
        if not config_file.exists():
            continue
        try:
            payload = json.loads(config_file.read_text("utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False
        if payload.get("database_backend") != "postgres":
            continue
        database_url = payload.get("database_url")
        if database_url is None:
            continue
        if not isinstance(database_url, str):
            return False
        try:
            make_url(database_url)
        except (ValueError, TypeError, ArgumentError):
            return False
    return True


def discard_first_install_proof(data_root: Path) -> None:
    """Clear the wizard provisioning proof after a successful engine switch."""
    layout = RuntimeEnvironments.for_root(data_root)
    journal = layout.provision_journal
    if _is_link(journal):
        raise StoragePathViolation("首次安装证明文件无效")
    if not journal.exists():
        return
    if _valid_provision_journal_payload(journal) is None:
        logger.warning("首次安装证明文件损坏，保留原文件")
        return
    try:
        journal.unlink(missing_ok=True)
    except OSError:
        logger.warning("首次安装成功后无法清理安装证明文件")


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
    if not root.exists():
        return
    shutil.rmtree(root)
    if root.exists() or _is_link(root):
        raise OSError("Engine environment could not be removed")
