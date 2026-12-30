"""Verifiable recovery points for a controlled Basic Memory engine switch.

The recovery point is deployment-level state outside every user's sync root.
It records the active pointer, every engine configuration and SQLite database,
every tracked project directory and the platform project mapping.  Every copy
is verified before a switch is allowed to start, and the same evidence drives
the automatic rollback after a failed business verification.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora.domain.projects import validate_directory_name
from memora.infrastructure.db.models import Project, Workspace
from memora.infrastructure.deployment import load_config
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    SharedEngineStorage,
    UserStorage,
)
from memora.infrastructure.runtime.environments import (
    RuntimePointer,
    RuntimeSelectionInvalid,
    active_environment,
    environment_version,
    read_pointer,
)
from memora.infrastructure.runtime.layout import shared_engine

logger = logging.getLogger(__name__)

RECOVERY_DIRECTORY = "engine-recovery"
RECOVERY_METADATA = "recovery.json"
RECOVERY_POINTER = "pointer.bin"
_SQLITE_SIDE_FILES = {
    "memory.db",
    "memory.db-wal",
    "memory.db-shm",
    "memory.db-journal",
}
_TRANSIENT_STORAGE_FILES = _SQLITE_SIDE_FILES | {
    "basic-memory.log",
    "watch-status.json",
}
_TRANSIENT_STORAGE_DIRECTORIES = {"fastembed_cache", ".cache", "__pycache__"}
_MAX_TREE_FILES = 100_000


class RecoveryUnavailable(RuntimeError):
    """No verifiable recovery point exists; a risky switch must not proceed."""

    def __init__(self, code: str = "recovery_point_unavailable") -> None:
        super().__init__(code)
        self.code = code


class RecoveryRestoreFailed(RuntimeError):
    """The recovery point could not be restored completely."""

    def __init__(self, code: str = "recovery_restore_failed") -> None:
        super().__init__(code)
        self.code = code


class TreeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: dict[str, str] = Field(default_factory=dict)
    directories: list[str] = Field(default_factory=list)
    root_identity: list[int] | None = None


class StorageSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^(shared|user:[0-9a-f-]{36})$")
    kind: Literal["shared", "user"]
    owner_id: str | None = None
    present: bool = False
    tree: TreeSnapshot = Field(default_factory=TreeSnapshot)
    database_present: bool = False
    database_fingerprint: dict[str, object] = Field(default_factory=dict)


class ProjectSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(max_length=512)
    owner_id: str
    directory_name: str
    present: bool = False
    tree: TreeSnapshot = Field(default_factory=TreeSnapshot)


class MappingRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    workspace_id: str
    memory_project_id: str | None = None
    memory_project_name: str
    root_path: str
    directory_name: str | None = None
    directory_key: str | None = None
    state: str
    is_default: bool
    revision: int


class WorkspaceRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    sync_pending: bool


class SourceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legacy: bool
    bundled: bool = False
    environment_id: str | None = None
    version: str | None = None
    python_present: bool
    pointer_present: bool
    pointer_sha256: str | None = None


class RecoveryMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    job_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source: SourceSnapshot
    storages: list[StorageSnapshot] = Field(default_factory=list)
    projects: list[ProjectSnapshot] = Field(default_factory=list)
    mappings: list[MappingRow] = Field(default_factory=list)
    workspaces: list[WorkspaceRow] = Field(default_factory=list)


@dataclass(frozen=True)
class RecoveryPoint:
    root: Path
    directory: Path
    metadata: RecoveryMetadata

    @property
    def job_id(self) -> str:
        return self.metadata.job_id

    def layout(self) -> RuntimeEnvironments:
        return RuntimeEnvironments.for_root(self.root)

    def storage_directory(self, key: str) -> Path:
        return self.layout().recovery_storage_directory(self.job_id, key)

    def project_directory(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.layout().recovery_project_directory(self.job_id, digest)


def recovery_root(root: Path) -> Path:
    return RuntimeEnvironments.for_root(Path(root).resolve()).recovery_root


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_tree(
    root: Path,
    *,
    skip_names: set[str] | None = None,
    skip_directories: set[str] | None = None,
) -> TreeSnapshot:
    """Hash a regular-file tree without following links or reading special files."""
    skip = skip_names or set()
    skip_dirs = skip_directories or set()
    root = Path(root)
    if _is_link(root):
        raise RecoveryUnavailable("recovery_source_invalid")
    if not root.exists():
        return TreeSnapshot()
    if not root.is_dir():
        raise RecoveryUnavailable("recovery_source_invalid")
    info = root.stat(follow_symlinks=False)
    files: dict[str, str] = {}
    directories: list[str] = []
    for current, names, filenames in os.walk(root, followlinks=False):
        directory = Path(current)
        if _is_link(directory) or not directory.is_dir():
            raise RecoveryUnavailable("recovery_source_invalid")
        relative = directory.relative_to(root).as_posix()
        if relative == "." and skip_dirs:
            names[:] = [name for name in names if name not in skip_dirs]
        if relative != ".":
            directories.append(relative)
        for name in names:
            path = directory / name
            if _is_link(path) or not path.is_dir():
                raise RecoveryUnavailable("recovery_source_invalid")
        for name in sorted(filenames):
            if relative == "." and name in skip:
                continue
            path = directory / name
            if _is_link(path) or not path.is_file():
                raise RecoveryUnavailable("recovery_source_invalid")
            relative_file = path.relative_to(root).as_posix()
            if len(files) >= _MAX_TREE_FILES:
                raise RecoveryUnavailable("recovery_point_too_large")
            files[relative_file] = _sha256_file(path)
    return TreeSnapshot(
        files=dict(sorted(files.items())),
        directories=sorted(directories),
        root_identity=[int(info.st_dev), int(info.st_ino)],
    )


def _copy_tree(
    source: Path,
    target: Path,
    snapshot: TreeSnapshot,
) -> None:
    """Copy the exact regular files and directories recorded by ``_scan_tree``."""
    if target.exists():
        if _is_link(target) or not target.is_dir() or any(target.iterdir()):
            raise RecoveryUnavailable("recovery_target_occupied")
    else:
        target.mkdir(parents=True, mode=0o700)
    for relative in snapshot.directories:
        directory = target.joinpath(*relative.split("/"))
        directory.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            directory.chmod(0o700)
    for relative in snapshot.files:
        file = source.joinpath(*relative.split("/"))
        destination = target.joinpath(*relative.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, destination)


def _tree_matches(
    path: Path,
    expected: TreeSnapshot,
    *,
    skip: set[str],
    skip_directories: set[str] | None = None,
) -> bool:
    try:
        actual = _scan_tree(
            path,
            skip_names=skip,
            skip_directories=skip_directories,
        )
    except (RecoveryUnavailable, OSError):
        return False
    return actual.files == expected.files and actual.directories == expected.directories


def _sqlite_fingerprint(path: Path) -> dict[str, object]:
    if _is_link(path) or not path.is_file():
        raise RecoveryUnavailable("recovery_database_invalid")
    tables: dict[str, int] = {}
    try:
        with closing(
            sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        ) as db:
            check = db.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise RecoveryUnavailable("recovery_database_invalid")
            user_version = db.execute("PRAGMA user_version").fetchone()
            names = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            for name in names:
                quoted = '"' + str(name).replace('"', '""') + '"'
                try:
                    count = db.execute(f"SELECT count(*) FROM {quoted}").fetchone()
                except sqlite3.OperationalError:
                    # Virtual tables may require an extension this reader
                    # deliberately does not load; integrity_check still covers
                    # the database file itself.
                    continue
                if count is not None:
                    tables[str(name)] = int(count[0])
    except sqlite3.Error as error:
        raise RecoveryUnavailable("recovery_database_invalid") from error
    return {
        "integrity": "ok",
        "user_version": int(user_version[0]) if user_version else 0,
        "tables": tables,
    }


def _backup_sqlite(source: Path, target: Path) -> None:
    if _is_link(source) or not source.is_file():
        raise RecoveryUnavailable("recovery_database_invalid")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if _is_link(target) or not target.is_file():
            raise RecoveryUnavailable("recovery_target_occupied")
        target.unlink()
    try:
        with (
            closing(
                sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(target)) as dst,
        ):
            src.backup(dst)
            dst.commit()
    except sqlite3.Error as error:
        raise RecoveryUnavailable("recovery_database_invalid") from error
    if os.name != "nt":
        target.chmod(0o600)


def _storage_key(
    storage: UserStorage | SharedEngineStorage,
) -> tuple[str, str, str | None]:
    if isinstance(storage, SharedEngineStorage):
        return "shared", "shared", None
    return f"user:{storage.owner_id}", "user", storage.owner_id


async def deployment_storages(
    root: Path,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[UserStorage | SharedEngineStorage]:
    """Every configured engine storage in the current deployment mode."""
    root = await asyncio.to_thread(lambda: Path(root).resolve())
    if shared_engine():
        return [SharedEngineStorage.for_root(root)]
    if session_factory is not None:
        async with session_factory() as session:
            owners = list(await session.scalars(select(Workspace.owner_id)))
        return [UserStorage.for_owner(root, owner) for owner in owners]
    users_dir = RuntimeEnvironments.for_root(root).users_directory
    if not users_dir.exists() and not _is_link(users_dir):
        return []
    if _is_link(users_dir) or not users_dir.is_dir():
        raise RecoveryUnavailable("recovery_source_invalid")
    result: list[UserStorage | SharedEngineStorage] = []
    for entry in sorted(users_dir.iterdir(), key=lambda item: item.name):
        if _is_link(entry) or not entry.is_dir():
            continue
        try:
            canonical = str(uuid.UUID(entry.name))
        except ValueError:
            continue
        if canonical != entry.name:
            continue
        result.append(UserStorage.for_owner(root, canonical))
    return result


async def _snapshot_mappings(
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> tuple[list[MappingRow], list[WorkspaceRow]]:
    if session_factory is None:
        return [], []
    async with session_factory() as session:
        workspaces = list(await session.scalars(select(Workspace)))
        projects = list(await session.scalars(select(Project)))
    return (
        [
            MappingRow(
                id=project.id,
                workspace_id=project.workspace_id,
                memory_project_id=project.memory_project_id,
                memory_project_name=project.memory_project_name,
                root_path=project.root_path,
                directory_name=project.directory_name,
                directory_key=project.directory_key,
                state=project.state,
                is_default=project.is_default,
                revision=project.revision,
            )
            for project in projects
        ],
        [
            WorkspaceRow(id=workspace.id, sync_pending=workspace.sync_pending)
            for workspace in workspaces
        ],
    )


def _project_targets(
    root: Path,
    storages: list[UserStorage | SharedEngineStorage],
    mappings: list[MappingRow],
    workspace_owners: dict[str, str],
) -> list[tuple[str, str, Path, UserStorage]]:
    targets: list[tuple[str, str, Path, UserStorage]] = []
    seen: set[str] = set()
    user_by_owner = {
        storage.owner_id: storage
        for storage in storages
        if isinstance(storage, UserStorage)
    }
    for row in mappings:
        if not row.directory_name:
            continue
        owner = workspace_owners.get(row.workspace_id)
        if not owner:
            continue
        name = validate_directory_name(row.directory_name)
        key = f"{owner}:{name}"
        if key in seen:
            continue
        seen.add(key)
        user_storage = user_by_owner.get(owner) or UserStorage.for_owner(root, owner)
        targets.append((key, owner, user_storage.project_root(name), user_storage))
    if mappings or workspace_owners:
        return targets
    # Direct service use without a platform database: snapshot every valid
    # direct project directory of each discovered user storage.
    for storage in storages:
        if not isinstance(storage, UserStorage):
            continue
        base = storage.project_root_dir
        if not base.exists() and not _is_link(base):
            continue
        if _is_link(base) or not base.is_dir():
            raise RecoveryUnavailable("recovery_source_invalid")
        for entry in sorted(base.iterdir(), key=lambda item: item.name):
            if _is_link(entry) or not entry.is_dir():
                continue
            try:
                name = validate_directory_name(entry.name)
            except ValueError:
                continue
            key = f"{storage.owner_id}:{name}"
            if key in seen:
                continue
            seen.add(key)
            targets.append((key, storage.owner_id, entry, storage))
    return targets


def _write_metadata(directory: Path, metadata: RecoveryMetadata) -> None:
    target = directory / RECOVERY_METADATA
    temporary = directory / f"{RECOVERY_METADATA}.{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_text(metadata.model_dump_json(indent=2), encoding="utf-8")
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _read_metadata(directory: Path) -> RecoveryMetadata:
    if _is_link(directory) or not directory.is_dir():
        raise RecoveryUnavailable("recovery_point_missing")
    path = directory / RECOVERY_METADATA
    if _is_link(path) or not path.is_file():
        raise RecoveryUnavailable("recovery_point_missing")
    try:
        return RecoveryMetadata.model_validate_json(path.read_bytes())
    except (OSError, ValueError, ValidationError) as error:
        raise RecoveryUnavailable("recovery_point_invalid") from error


def _pointer_state(root: Path) -> tuple[bool, bytes | None]:
    pointer = RuntimeEnvironments.for_root(root).pointer_file
    if pointer.exists() or _is_link(pointer):
        if _is_link(pointer) or not pointer.is_file():
            raise RecoveryUnavailable("pointer_invalid")
        try:
            payload = pointer.read_bytes()
        except OSError as error:
            raise RecoveryUnavailable("pointer_invalid") from error
        return True, payload
    return False, None


def _create_sync(
    root: Path,
    directory: Path,
    job_id: str,
    storages: list[UserStorage | SharedEngineStorage],
    mappings: list[MappingRow],
    workspaces: list[WorkspaceRow],
    workspace_owners: dict[str, str],
) -> RecoveryMetadata:
    root = Path(root).resolve()
    layout = RuntimeEnvironments.for_root(root)
    try:
        deployment = load_config(root)
    except (RuntimeError, ValueError):
        deployment = None
    if deployment is not None:
        try:
            driver = make_url(deployment.database_url).drivername
        except (ValueError, TypeError, ArgumentError):
            driver = None
        if driver in {"postgresql", "postgresql+asyncpg"}:
            # A deployment-level PostgreSQL engine has no local verifiable file
            # snapshot; refuse risky switches even before any config.json exists.
            raise RecoveryUnavailable("recovery_point_unavailable")
    if _is_link(root) or not root.is_dir():
        raise RecoveryUnavailable("recovery_source_invalid")
    if directory.exists() or _is_link(directory):
        raise RecoveryUnavailable("recovery_target_occupied")
    try:
        selection = active_environment(root)
    except RuntimeSelectionInvalid as error:
        raise RecoveryUnavailable("runtime_selection_invalid") from error
    try:
        read_pointer(root)
    except RuntimeSelectionInvalid as error:
        raise RecoveryUnavailable("runtime_selection_invalid") from error
    pointer_present, pointer_bytes = _pointer_state(root)
    python_present = selection.python.is_file()
    source_version = environment_version(selection.root) if python_present else None
    if python_present and not source_version:
        raise RecoveryUnavailable("runtime_selection_invalid")
    source = SourceSnapshot(
        legacy=selection.legacy,
        bundled=selection.bundled,
        environment_id=selection.environment_id,
        version=selection.version or source_version,
        python_present=python_present,
        pointer_present=pointer_present,
        pointer_sha256=_sha256_bytes(pointer_bytes) if pointer_bytes else None,
    )
    parent = directory.parent
    if parent.exists() and (_is_link(parent) or not parent.is_dir()):
        raise RecoveryUnavailable("recovery_target_occupied")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        parent.chmod(0o700)
    directory.mkdir(mode=0o700)
    try:
        if pointer_present and pointer_bytes is not None:
            pointer_copy = directory / RECOVERY_POINTER
            pointer_copy.write_bytes(pointer_bytes)
            if os.name != "nt":
                pointer_copy.chmod(0o600)
            if _sha256_file(pointer_copy) != source.pointer_sha256:
                raise RecoveryUnavailable("recovery_point_invalid")

        storage_snapshots: list[StorageSnapshot] = []
        for storage in storages:
            key, kind, owner_id = _storage_key(storage)
            target = layout.recovery_storage_directory(job_id, key)
            tree_target = layout.recovery_storage_tree(job_id, key)
            config_dir = storage.basic_memory_dir
            present = config_dir.exists() or _is_link(config_dir)
            config_file = storage.config_file
            if config_file.exists() or _is_link(config_file):
                if _is_link(config_file) or not config_file.is_file():
                    raise RecoveryUnavailable("recovery_source_invalid")
                try:
                    config_data = json.loads(config_file.read_text("utf-8"))
                except (OSError, ValueError) as error:
                    raise RecoveryUnavailable("recovery_source_invalid") from error
                if (
                    isinstance(config_data, dict)
                    and config_data.get("database_backend") == "postgres"
                ):
                    # A remote PostgreSQL database has no local file snapshot;
                    # without a disposable clone we cannot prove a recovery point.
                    raise RecoveryUnavailable("recovery_point_unavailable")
            tree = TreeSnapshot()
            database_present = False
            fingerprint: dict[str, object] = {}
            if present:
                if _is_link(config_dir) or not config_dir.is_dir():
                    raise RecoveryUnavailable("recovery_source_invalid")
                tree = _scan_tree(
                    config_dir,
                    skip_names=_TRANSIENT_STORAGE_FILES,
                    skip_directories=_TRANSIENT_STORAGE_DIRECTORIES,
                )
                source_fingerprint: dict[str, object] = {}
                database = storage.database
                if database.exists() or _is_link(database):
                    database_present = True
                    source_fingerprint = _sqlite_fingerprint(database)
                target.mkdir(parents=True, mode=0o700)
                if os.name != "nt":
                    target.chmod(0o700)
                if database_present:
                    snapshot_database = layout.recovery_storage_database(
                        job_id, key, storage.database.name
                    )
                    _backup_sqlite(database, snapshot_database)
                    fingerprint = _sqlite_fingerprint(snapshot_database)
                    if fingerprint.get("tables") != source_fingerprint.get(
                        "tables"
                    ) or (
                        fingerprint.get("user_version")
                        != source_fingerprint.get("user_version")
                    ):
                        raise RecoveryUnavailable("recovery_database_inconsistent")
                _copy_tree(config_dir, tree_target, tree)
                if not _tree_matches(tree_target, tree, skip=set()):
                    raise RecoveryUnavailable("recovery_point_invalid")
            storage_snapshots.append(
                StorageSnapshot(
                    key=key,
                    kind=kind,
                    owner_id=owner_id,
                    present=present,
                    tree=tree,
                    database_present=database_present,
                    database_fingerprint=fingerprint,
                )
            )

        project_snapshots: list[ProjectSnapshot] = []
        for key, owner, project_root, _storage in _project_targets(
            root, storages, mappings, workspace_owners
        ):
            if not project_root.exists() and not _is_link(project_root):
                project_snapshots.append(
                    ProjectSnapshot(
                        key=key,
                        owner_id=owner,
                        directory_name=project_root.name,
                        present=False,
                    )
                )
                continue
            if _is_link(project_root) or not project_root.is_dir():
                raise RecoveryUnavailable("recovery_source_invalid")
            tree = _scan_tree(project_root)
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            tree_target = layout.recovery_project_tree(job_id, digest)
            tree_target.parent.mkdir(parents=True, mode=0o700)
            if os.name != "nt":
                tree_target.parent.chmod(0o700)
            _copy_tree(project_root, tree_target, tree)
            if not _tree_matches(tree_target, tree, skip=set()):
                raise RecoveryUnavailable("recovery_point_invalid")
            project_snapshots.append(
                ProjectSnapshot(
                    key=key,
                    owner_id=owner,
                    directory_name=project_root.name,
                    present=True,
                    tree=tree,
                )
            )

        metadata = RecoveryMetadata(
            job_id=job_id,
            source=source,
            storages=storage_snapshots,
            projects=project_snapshots,
            mappings=mappings,
            workspaces=workspaces,
        )
        _write_metadata(directory, metadata)
        verify_sync(root, directory, metadata)
        return metadata
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


async def create_recovery_point(
    root: Path,
    *,
    job_id: str,
    storages: list[UserStorage | SharedEngineStorage] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> RecoveryPoint:
    """Create and verify a complete recovery point for the active deployment."""
    try:
        canonical_job = str(uuid.UUID(job_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise RecoveryUnavailable("recovery_point_invalid") from error
    root = await asyncio.to_thread(lambda: Path(root).resolve())
    directory = RuntimeEnvironments.for_root(root).recovery_directory(canonical_job)
    if storages is None:
        storages = await deployment_storages(root, session_factory)
    mappings, workspaces = await _snapshot_mappings(session_factory)
    workspace_owners: dict[str, str] = {}
    if session_factory is not None:
        async with session_factory() as session:
            for workspace in await session.scalars(select(Workspace)):
                workspace_owners[workspace.id] = workspace.owner_id
    metadata = await asyncio.to_thread(
        _create_sync,
        root,
        directory,
        canonical_job,
        storages,
        mappings,
        workspaces,
        workspace_owners,
    )
    return RecoveryPoint(root=root, directory=directory, metadata=metadata)


def verify_sync(
    root: Path,
    directory: Path,
    metadata: RecoveryMetadata,
) -> None:
    root = Path(root).resolve()
    layout = RuntimeEnvironments.for_root(root)
    if _is_link(directory) or not directory.is_dir():
        raise RecoveryUnavailable("recovery_point_missing")
    pointer_copy = directory / RECOVERY_POINTER
    if metadata.source.pointer_present:
        if _is_link(pointer_copy) or not pointer_copy.is_file():
            raise RecoveryUnavailable("recovery_point_invalid")
        if _sha256_file(pointer_copy) != metadata.source.pointer_sha256:
            raise RecoveryUnavailable("recovery_point_invalid")
    elif pointer_copy.exists():
        raise RecoveryUnavailable("recovery_point_invalid")
    for storage in metadata.storages:
        target = layout.recovery_storage_directory(metadata.job_id, storage.key)
        tree_target = layout.recovery_storage_tree(metadata.job_id, storage.key)
        if not storage.present:
            continue
        if _is_link(target) or not target.is_dir():
            raise RecoveryUnavailable("recovery_point_invalid")
        if not _tree_matches(tree_target, storage.tree, skip=set()):
            raise RecoveryUnavailable("recovery_point_invalid")
        database = layout.recovery_storage_database(
            metadata.job_id, storage.key, "memory.db"
        )
        if storage.database_present:
            if _is_link(database) or not database.is_file():
                raise RecoveryUnavailable("recovery_point_invalid")
            fingerprint = _sqlite_fingerprint(database)
            if fingerprint != storage.database_fingerprint:
                raise RecoveryUnavailable("recovery_point_invalid")
        elif database.exists():
            raise RecoveryUnavailable("recovery_point_invalid")
    for project in metadata.projects:
        if not project.present:
            continue
        tree_target = layout.recovery_project_tree(
            metadata.job_id,
            hashlib.sha256(project.key.encode("utf-8")).hexdigest(),
        )
        if _is_link(tree_target.parent) or not tree_target.is_dir():
            raise RecoveryUnavailable("recovery_point_invalid")
        if not _tree_matches(tree_target, project.tree, skip=set()):
            raise RecoveryUnavailable("recovery_point_invalid")


async def verify_recovery_point(point: RecoveryPoint) -> None:
    await asyncio.to_thread(verify_sync, point.root, point.directory, point.metadata)


def _validate_restore_targets(
    root: Path,
    metadata: RecoveryMetadata,
    storages_by_key: dict[str, UserStorage | SharedEngineStorage],
) -> None:
    for storage in metadata.storages:
        target = storages_by_key.get(storage.key)
        if target is None:
            raise RecoveryRestoreFailed("recovery_target_missing")
        config_dir = target.basic_memory_dir
        if _is_link(config_dir):
            raise RecoveryRestoreFailed("recovery_target_invalid")
    for project in metadata.projects:
        if not project.present:
            continue
        target = UserStorage.for_owner(root, project.owner_id).project_root(
            project.directory_name
        )
        if _is_link(target) or not target.is_dir():
            raise RecoveryRestoreFailed("project_root_changed")
        if project.tree.root_identity is not None:
            info = target.stat(follow_symlinks=False)
            if [int(info.st_dev), int(info.st_ino)] != project.tree.root_identity:
                raise RecoveryRestoreFailed("project_root_changed")


def _remove_extra(
    target: Path,
    files: dict[str, str],
    directories: list[str],
    *,
    skip_directories: set[str] | None = None,
) -> None:
    expected_dirs = set(directories)
    keep_dirs = skip_directories or set()
    for current, names, filenames in os.walk(target, topdown=False, followlinks=False):
        directory = Path(current)
        relative = directory.relative_to(target).as_posix()
        if relative != "." and relative.split("/")[0] in keep_dirs:
            continue
        for name in filenames:
            path = directory / name
            key = f"{relative}/{name}" if relative != "." else name
            if key not in files:
                if _is_link(path) or path.is_dir():
                    raise RecoveryRestoreFailed("recovery_target_invalid")
                path.unlink()
        for name in names:
            path = directory / name
            key = f"{relative}/{name}" if relative != "." else name
            if relative == "." and name in keep_dirs:
                continue
            if key not in expected_dirs:
                if _is_link(path):
                    raise RecoveryRestoreFailed("recovery_target_invalid")
                shutil.rmtree(path)


def _restore_tree(
    snapshot_dir: Path,
    target: Path,
    tree: TreeSnapshot,
    *,
    skip_directories: set[str] | None = None,
    skip_files: set[str] | None = None,
    tighten_permissions: bool = True,
) -> None:
    if _is_link(target):
        raise RecoveryRestoreFailed("recovery_target_invalid")
    target.mkdir(parents=True, exist_ok=True)
    if tighten_permissions and os.name != "nt":
        target.chmod(0o700)
    for relative in tree.directories:
        directory = target.joinpath(*relative.split("/"))
        if _is_link(directory):
            raise RecoveryRestoreFailed("recovery_target_invalid")
        directory.mkdir(parents=True, exist_ok=True)
    _remove_extra(
        target,
        tree.files,
        tree.directories,
        skip_directories=skip_directories,
    )
    for relative in tree.files:
        source = snapshot_dir.joinpath(*relative.split("/"))
        destination = target.joinpath(*relative.split("/"))
        if _is_link(source) or not source.is_file():
            raise RecoveryRestoreFailed("recovery_point_invalid")
        if _is_link(destination.parent):
            raise RecoveryRestoreFailed("recovery_target_invalid")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if _is_link(destination):
            raise RecoveryRestoreFailed("recovery_target_invalid")
        temporary = destination.with_name(
            f"{destination.name}.{uuid.uuid4().hex}.restore.tmp"
        )
        try:
            shutil.copy2(source, temporary)
            if tighten_permissions and os.name != "nt":
                temporary.chmod(0o600)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    if not _tree_matches(
        target,
        tree,
        skip=skip_files or set(),
        skip_directories=skip_directories,
    ):
        raise RecoveryRestoreFailed("recovery_restore_incomplete")


_SIDECAR_WAIT_SECONDS = 2.0
_SIDECAR_BACKOFF_INITIAL = 0.05
_SIDECAR_BACKOFF_MAX = 0.25


def _unlink_sidecar(
    side_path: Path,
    *,
    guard: Callable[[], None] | None = None,
) -> None:
    """Remove a SQLite sidecar file, retrying only Windows sharing conflicts."""
    started = time.monotonic()
    deadline = started + _SIDECAR_WAIT_SECONDS
    delay = _SIDECAR_BACKOFF_INITIAL
    attempt = 0
    while True:
        if _is_link(side_path):
            raise RecoveryRestoreFailed("recovery_target_invalid")
        if guard is not None:
            guard()
        attempt += 1
        try:
            side_path.unlink()
            if attempt > 1:
                logger.info(
                    "SQLite 辅助文件 %s 在短暂占用后已释放（attempts=%d wait_ms=%d）",
                    side_path.name,
                    attempt,
                    int((time.monotonic() - started) * 1000),
                )
            return
        except FileNotFoundError:
            return
        except OSError as error:
            winerror = getattr(error, "winerror", None)
            transient = os.name == "nt" and winerror == 32
            if not transient or time.monotonic() >= deadline:
                if transient:
                    logger.warning(
                        "SQLite 辅助文件 %s 仍被占用（winerror=%s attempts=%d wait_ms=%d）",
                        side_path.name,
                        winerror,
                        attempt,
                        int((time.monotonic() - started) * 1000),
                    )
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.5, _SIDECAR_BACKOFF_MAX)


def _restore_storages(
    point: RecoveryPoint,
    storages_by_key: dict[str, UserStorage | SharedEngineStorage],
    guard: Callable[[], None] | None = None,
) -> None:
    for storage in point.metadata.storages:
        target_storage = storages_by_key[storage.key]
        config_dir = target_storage.basic_memory_dir
        source_tree = point.layout().recovery_storage_tree(point.job_id, storage.key)
        if not storage.present:
            continue
        if _is_link(config_dir):
            raise RecoveryRestoreFailed("recovery_target_invalid")
        config_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            config_dir.chmod(0o700)
        for side in ("memory.db-wal", "memory.db-shm", "memory.db-journal"):
            side_path = config_dir / side
            if side_path.exists() or _is_link(side_path):
                _unlink_sidecar(side_path, guard=guard)
        _restore_tree(
            source_tree,
            config_dir,
            storage.tree,
            skip_directories=_TRANSIENT_STORAGE_DIRECTORIES,
            skip_files=_TRANSIENT_STORAGE_FILES,
        )
        database_target = target_storage.database
        if storage.database_present:
            source_database = point.layout().recovery_storage_database(
                point.job_id, storage.key, target_storage.database.name
            )
            if _is_link(source_database) or not source_database.is_file():
                raise RecoveryRestoreFailed("recovery_point_invalid")
            temporary = config_dir / f"memory.db.{uuid.uuid4().hex}.restore.tmp"
            try:
                shutil.copy2(source_database, temporary)
                if os.name != "nt":
                    temporary.chmod(0o600)
                temporary.replace(database_target)
            finally:
                temporary.unlink(missing_ok=True)
            if _sqlite_fingerprint(database_target) != storage.database_fingerprint:
                raise RecoveryRestoreFailed("recovery_restore_incomplete")
        elif database_target.exists():
            database_target.unlink()
        if not _tree_matches(
            config_dir,
            storage.tree,
            skip=_TRANSIENT_STORAGE_FILES,
            skip_directories=_TRANSIENT_STORAGE_DIRECTORIES,
        ):
            raise RecoveryRestoreFailed("recovery_restore_incomplete")


def _restore_projects(point: RecoveryPoint) -> None:
    for project in point.metadata.projects:
        if not project.present:
            continue
        target = UserStorage.for_owner(point.root, project.owner_id).project_root(
            project.directory_name
        )
        source_tree = point.layout().recovery_project_tree(
            point.job_id,
            hashlib.sha256(project.key.encode("utf-8")).hexdigest(),
        )
        _restore_tree(source_tree, target, project.tree, tighten_permissions=False)


async def _restore_mappings(
    point: RecoveryPoint,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> None:
    if session_factory is None:
        return
    async with session_factory() as session:
        for row in point.metadata.mappings:
            result = await session.execute(
                update(Project)
                .where(Project.id == row.id)
                .values(
                    memory_project_id=row.memory_project_id,
                    memory_project_name=row.memory_project_name,
                    root_path=row.root_path,
                    directory_name=row.directory_name,
                    directory_key=row.directory_key,
                    state=row.state,
                    is_default=row.is_default,
                    revision=row.revision,
                )
            )
            if result.rowcount == 0:
                await session.rollback()
                raise RecoveryRestoreFailed("recovery_mapping_missing")
        for workspace in point.metadata.workspaces:
            result = await session.execute(
                update(Workspace)
                .where(Workspace.id == workspace.id)
                .values(sync_pending=workspace.sync_pending)
            )
            if result.rowcount == 0:
                await session.rollback()
                raise RecoveryRestoreFailed("recovery_mapping_missing")
        await session.commit()


def _restore_pointer(
    point: RecoveryPoint, guard: Callable[[], None] | None = None
) -> None:
    pointer_path = point.layout().pointer_file
    if pointer_path.exists() and (_is_link(pointer_path) or not pointer_path.is_file()):
        raise RecoveryRestoreFailed("recovery_target_invalid")
    if point.metadata.source.pointer_present:
        source = point.directory / RECOVERY_POINTER
        if _is_link(source) or not source.is_file():
            raise RecoveryRestoreFailed("recovery_point_invalid")
        if guard is not None:
            guard()
        payload = source.read_bytes()
        temporary = pointer_path.with_name(
            f"{pointer_path.name}.{uuid.uuid4().hex}.restore.tmp"
        )
        try:
            temporary.write_bytes(payload)
            if os.name != "nt":
                temporary.chmod(0o600)
            temporary.replace(pointer_path)
            if os.name != "nt":
                pointer_path.chmod(0o600)
        finally:
            temporary.unlink(missing_ok=True)
    else:
        if guard is not None:
            guard()
        if pointer_path.exists():
            pointer_path.unlink()
    try:
        current = active_environment(point.root)
    except RuntimeSelectionInvalid as error:
        raise RecoveryRestoreFailed("runtime_restore_invalid") from error
    source = point.metadata.source
    if (
        current.legacy != source.legacy
        or current.bundled != source.bundled
        or current.environment_id != source.environment_id
        or (current.version or environment_version(current.root)) != source.version
    ):
        raise RecoveryRestoreFailed("runtime_restore_invalid")
    if source.python_present and not current.python.is_file():
        raise RecoveryRestoreFailed("runtime_restore_invalid")


async def restore_recovery_point(
    point: RecoveryPoint,
    *,
    storages_by_key: dict[str, UserStorage | SharedEngineStorage],
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Restore pointer, configurations, databases, files and project mapping."""
    await verify_recovery_point(point)
    await asyncio.to_thread(
        _validate_restore_targets, point.root, point.metadata, storages_by_key
    )
    if guard is not None:
        await asyncio.to_thread(guard)
    await asyncio.to_thread(_restore_storages, point, storages_by_key, guard)
    await asyncio.to_thread(_restore_projects, point)
    await _restore_mappings(point, session_factory)
    await asyncio.to_thread(_restore_pointer, point, guard)
    await verify_recovery_point(point)
    return {
        "storages": len(point.metadata.storages),
        "projects": sum(1 for item in point.metadata.projects if item.present),
        "mappings": len(point.metadata.mappings),
    }


def load_recovery_point(root: Path, job_id: str) -> RecoveryPoint | None:
    try:
        canonical = str(uuid.UUID(job_id))
    except (ValueError, TypeError, AttributeError):
        return None
    directory = RuntimeEnvironments.for_root(root).recovery_directory(canonical)
    if not directory.exists() and not _is_link(directory):
        return None
    try:
        metadata = _read_metadata(directory)
        verify_sync(Path(root).resolve(), directory, metadata)
    except RecoveryUnavailable:
        return None
    return RecoveryPoint(
        root=Path(root).resolve(), directory=directory, metadata=metadata
    )


def pointer_differs_from_recovery(point: RecoveryPoint) -> bool:
    """Whether the durable pointer no longer matches the recovery point."""
    try:
        present, payload = _pointer_state(point.root)
    except RecoveryUnavailable:
        return True
    if present != point.metadata.source.pointer_present:
        return True
    if payload is None:
        return False
    return _sha256_bytes(payload) != point.metadata.source.pointer_sha256


def _pointer_payload_is_candidate(
    payload: bytes,
    *,
    candidate_environment_id: str | None,
    candidate_version: str | None,
    expected_sha256: str | None = None,
) -> bool:
    if expected_sha256 is not None:
        return _sha256_bytes(payload) == expected_sha256
    if candidate_environment_id is None or candidate_version is None:
        return False
    try:
        pointer = RuntimePointer.model_validate_json(payload)
    except (ValueError, ValidationError):
        return False
    return bool(
        pointer.source == "managed"
        and pointer.environment_id == candidate_environment_id
        and pointer.version == candidate_version
    )


def pointer_attribution(
    point: RecoveryPoint,
    *,
    candidate_environment_id: str | None,
    candidate_version: str | None,
    expected_sha256: str | None = None,
) -> Literal["unchanged", "candidate", "foreign"]:
    """Classify the current pointer before any restore overwrites it."""
    try:
        present, payload = _pointer_state(point.root)
    except RecoveryUnavailable:
        return "foreign"
    source = point.metadata.source
    if present == source.pointer_present:
        if payload is None:
            return "unchanged"
        if source.pointer_sha256 and _sha256_bytes(payload) == source.pointer_sha256:
            return "unchanged"
    if (
        present
        and payload is not None
        and _pointer_payload_is_candidate(
            payload,
            candidate_environment_id=candidate_environment_id,
            candidate_version=candidate_version,
            expected_sha256=expected_sha256,
        )
    ):
        return "candidate"
    return "foreign"


def pointer_matches_candidate(
    root: Path,
    *,
    candidate_environment_id: str | None,
    candidate_version: str | None,
    expected_sha256: str | None = None,
) -> bool:
    """Whether the current durable pointer names this switch's candidate."""
    try:
        present, payload = _pointer_state(root)
    except RecoveryUnavailable:
        return False
    return bool(
        present
        and payload is not None
        and _pointer_payload_is_candidate(
            payload,
            candidate_environment_id=candidate_environment_id,
            candidate_version=candidate_version,
            expected_sha256=expected_sha256,
        )
    )


def pointer_matches_task(
    root: Path,
    *,
    candidate_environment_id: str | None,
    candidate_version: str | None,
    expected_sha256: str | None = None,
) -> bool:
    """Whether the durable pointer is the exact artifact published by this task."""
    return pointer_matches_candidate(
        root,
        candidate_environment_id=candidate_environment_id,
        candidate_version=candidate_version,
        expected_sha256=expected_sha256,
    )


def discard_recovery_point(point: RecoveryPoint) -> None:
    if _is_link(point.directory) or not point.directory.is_dir():
        return
    shutil.rmtree(point.directory, ignore_errors=True)
    parent = point.directory.parent
    if parent.is_dir():
        try:
            next(parent.iterdir())
        except StopIteration:
            with contextlib.suppress(OSError):
                parent.rmdir()
        except OSError:
            pass


async def discard_recovery_point_async(point: RecoveryPoint) -> None:
    await asyncio.to_thread(discard_recovery_point, point)
