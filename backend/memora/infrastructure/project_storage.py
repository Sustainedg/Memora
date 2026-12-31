"""Explicit filesystem path objects and safe directory operations."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from memora.domain.projects import directory_key as compute_directory_key
from memora.domain.projects import validate_directory_name

MAX_PATH_LENGTH = 2048
_RAW_SEPARATOR = re.compile(r"[\\/]+")
LEGACY_RUNTIME_DIRECTORY = "basic-memory-runtime"
RUNTIME_ENVIRONMENTS_DIRECTORY = "basic-memory-environments"
RUNTIME_POINTER_FILE = "engine-runtime.json"
RUNTIME_COMPATIBILITY_FILE = "engine-compatibility.json"
RUNTIME_RECOVERY_DIRECTORY = "engine-recovery"


class StoragePathViolation(ValueError):
    """A path escapes its authorized root or uses a link/Junction."""


class StorageConflict(FileExistsError):
    """The requested directory name is already occupied."""


class ProjectDirectoryMissing(StoragePathViolation):
    """A registered Project directory no longer exists."""


class StorageCapabilityUnavailable(StorageConflict):
    """The filesystem cannot provide an atomic no-replace directory rename."""


def validate_path_length(path: Path) -> None:
    if len(str(path)) > MAX_PATH_LENGTH:
        raise StoragePathViolation("存储路径长度超出限制")


def _absolute_path(value: str | Path, *, label: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value):
        raise StoragePathViolation(f"{label}必须为绝对路径")
    text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise StoragePathViolation(f"{label}包含非法字符")
    path = Path(text)
    if not path.is_absolute():
        raise StoragePathViolation(f"{label}必须为绝对路径")
    if any(part in {".", ".."} for part in _RAW_SEPARATOR.split(text)[1:]):
        raise StoragePathViolation(f"{label}不能包含相对路径段")
    return path


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def _check_existing_chain(root: Path, target: Path) -> None:
    """Reject links and non-directories before any resolve() call."""
    validate_path_length(target)
    root_text = os.path.normcase(os.path.normpath(str(root)))
    target_text = os.path.normcase(os.path.normpath(str(target)))
    if target_text == root_text:
        if target.exists() and (not target.is_dir() or _is_link(target)):
            raise StoragePathViolation("存储根目录无效")
        return
    try:
        relative = target.relative_to(root)
    except ValueError as error:
        raise StoragePathViolation("路径必须位于授权存储根目录内") from error
    if not relative.parts or any(part in {".", ".."} for part in relative.parts):
        raise StoragePathViolation("路径包含非法片段")
    current = root
    if current.exists() and (not current.is_dir() or _is_link(current)):
        raise StoragePathViolation("存储根目录无效")
    for part in relative.parts:
        current = current / part
        if not current.exists():
            break
        if _is_link(current) or not current.is_dir():
            raise StoragePathViolation("存储路径不能包含符号链接、联接点或文件")


def _canonical_uuid(value: str, *, label: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as error:
        raise StoragePathViolation(f"{label}无效") from error


@dataclass(frozen=True)
class UserStorage:
    data_root: Path
    owner_id: str

    @classmethod
    def for_owner(cls, data_root: str | Path, owner_id: str) -> UserStorage:
        root = _absolute_path(data_root, label="数据根目录").resolve()
        return cls(root, _canonical_uuid(owner_id, label="用户标识"))

    @classmethod
    def for_workspace(
        cls, data_root: str | Path, owner_id: str, data_dir: str
    ) -> UserStorage:
        storage = cls.for_owner(data_root, owner_id)
        raw = _absolute_path(data_dir, label="工作区目录")
        expected = storage.home
        if os.path.normcase(os.path.normpath(str(raw))) != os.path.normcase(
            os.path.normpath(str(expected))
        ):
            raise StoragePathViolation("工作区目录与所属用户不一致")
        _check_existing_chain(storage.data_root, raw)
        if raw.exists() and (raw.resolve() != expected.resolve()):
            raise StoragePathViolation("工作区目录指向了其他位置")
        return storage

    @property
    def users_dir(self) -> Path:
        return self.data_root / "users"

    @property
    def home(self) -> Path:
        return self.users_dir / self.owner_id

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def basic_memory_dir(self) -> Path:
        return self.config_dir / "basic-memory"

    @property
    def config_file(self) -> Path:
        return self.basic_memory_dir / "config.json"

    @property
    def database(self) -> Path:
        return self.basic_memory_dir / "memory.db"

    @property
    def memora_dir(self) -> Path:
        return self.config_dir / "memora"

    @property
    def history_root(self) -> Path:
        return self.memora_dir / "history"

    def history_dir(self, project_id: str) -> Path:
        return self.history_root / _canonical_uuid(project_id, label="项目标识")

    @property
    def logs_dir(self) -> Path:
        return self.memora_dir / "logs"

    @property
    def log_file(self) -> Path:
        return self.logs_dir / "basic-memory-api.log"

    @property
    def runtime_dir(self) -> Path:
        return self.memora_dir / "runtime"

    @property
    def snapshot_file(self) -> Path:
        return self.runtime_dir / "vector-job.json"

    @property
    def engine_start_dir(self) -> Path:
        return self.basic_memory_dir

    @property
    def placeholder_dir(self) -> Path:
        return self.basic_memory_dir / "empty"

    @property
    def project_root_dir(self) -> Path:
        return self.home / "project"

    def project_root(self, directory_name: str) -> Path:
        name = validate_directory_name(directory_name)
        path = self.project_root_dir / name
        validate_path_length(path)
        return path


@dataclass(frozen=True)
class SharedEngineStorage:
    data_root: Path

    @property
    def users_dir(self) -> Path:
        return self.data_root / "users"

    @classmethod
    def for_root(cls, data_root: str | Path) -> SharedEngineStorage:
        root = _absolute_path(data_root, label="数据根目录").resolve()
        storage = cls(root)
        shared = storage.root
        if shared.exists() and (not shared.is_dir() or _is_link(shared)):
            raise StoragePathViolation("共享引擎目录无效")
        return storage

    @property
    def root(self) -> Path:
        return self.data_root / "shared-engine"

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def basic_memory_dir(self) -> Path:
        """The shared engine keeps its Basic Memory state directly in config."""
        return self.config_dir

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def database(self) -> Path:
        return self.config_dir / "memory.db"

    @property
    def main_root(self) -> Path:
        return self.root / "notes"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def log_file(self) -> Path:
        return self.logs_dir / "basic-memory-api.log"

    @property
    def runtime_dir(self) -> Path:
        return self.root / "runtime"

    @property
    def snapshot_file(self) -> Path:
        return self.runtime_dir / "vector-job.json"

    @property
    def active_marker(self) -> Path:
        """Deployment marker recording that the shared engine last served users."""
        return self.root / "active"

    @property
    def engine_start_dir(self) -> Path:
        return self.config_dir

    @property
    def placeholder_dir(self) -> Path:
        return self.config_dir / "empty"


@dataclass(frozen=True)
class RuntimeEnvironments:
    """Deployment-wide engine environments and durable upgrade metadata.

    These paths deliberately live outside every user's sync root and outside the
    shared engine data directory. The legacy ``basic-memory-runtime`` stays the
    compatible environment whenever no active pointer exists.
    """

    data_root: Path

    @classmethod
    def for_root(cls, data_root: str | Path) -> RuntimeEnvironments:
        root = _absolute_path(data_root, label="数据根目录").resolve()
        if root.exists() and (not root.is_dir() or _is_link(root)):
            raise StoragePathViolation("数据根目录无效")
        return cls(root)

    @property
    def legacy_root(self) -> Path:
        return self.data_root / LEGACY_RUNTIME_DIRECTORY

    @property
    def environments_root(self) -> Path:
        return self.data_root / RUNTIME_ENVIRONMENTS_DIRECTORY

    @property
    def pointer_file(self) -> Path:
        return self.data_root / RUNTIME_POINTER_FILE

    @property
    def provision_journal(self) -> Path:
        return self.data_root / "engine-provision.json"

    @property
    def deployment_file(self) -> Path:
        return self.data_root / "deployment.json"

    @property
    def compatibility_file(self) -> Path:
        return self.data_root / RUNTIME_COMPATIBILITY_FILE

    @property
    def pip_cache_dir(self) -> Path:
        return self.data_root / "pip-cache"

    @property
    def users_directory(self) -> Path:
        return self.data_root / "users"

    @property
    def recovery_root(self) -> Path:
        return self.data_root / RUNTIME_RECOVERY_DIRECTORY

    def recovery_directory(self, job_id: str) -> Path:
        canonical = _canonical_uuid(job_id, label="任务标识")
        return self.recovery_root / canonical

    def recovery_storage_directory(self, job_id: str, key: str) -> Path:
        if key == "shared":
            safe = "shared"
        elif key.startswith("user:"):
            safe = "user_" + _canonical_uuid(key[5:], label="用户标识")
        else:
            raise StoragePathViolation("恢复点存储标识无效")
        return self.recovery_directory(job_id) / "storages" / safe

    def recovery_storage_tree(self, job_id: str, key: str) -> Path:
        return self.recovery_storage_directory(job_id, key) / "files"

    def recovery_storage_database(self, job_id: str, key: str, name: str) -> Path:
        if name not in {"memory.db"}:
            raise StoragePathViolation("恢复点数据库名称无效")
        return self.recovery_storage_directory(job_id, key) / name

    def recovery_project_directory(self, job_id: str, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise StoragePathViolation("恢复点项目标识无效")
        return self.recovery_directory(job_id) / "projects" / digest

    def recovery_project_tree(self, job_id: str, digest: str) -> Path:
        return self.recovery_project_directory(job_id, digest) / "files"

    def environment_root(self, environment_id: str) -> Path:
        canonical = _canonical_uuid(environment_id, label="环境标识")
        return self.environments_root / canonical

    def ensure_environments_root(self) -> Path:
        if not self.data_root.is_dir() or _is_link(self.data_root):
            raise StoragePathViolation("数据根目录无效")
        _ensure_directory(self.environments_root, self.data_root)
        return self.environments_root

    def ensure_pip_cache_dir(self) -> Path:
        if not self.data_root.is_dir() or _is_link(self.data_root):
            raise StoragePathViolation("数据根目录无效")
        return _ensure_directory(self.pip_cache_dir, self.data_root)


@dataclass(frozen=True)
class PreflightSandbox:
    """Isolated temporary sandbox used by engine compatibility preflight."""

    root: Path

    @classmethod
    def for_root(cls, root: str | Path) -> PreflightSandbox:
        path = _absolute_path(root, label="预检沙箱")
        # Check the link before resolving: a link to a directory would otherwise
        # be reported as a plain directory and silently accepted.
        if _is_link(path) or (path.exists() and not path.is_dir()):
            raise StoragePathViolation("预检沙箱目录无效")
        return cls(path.resolve())

    @property
    def cache_dir(self) -> Path:
        return self.root / "preflight-cache"

    @property
    def temp_dir(self) -> Path:
        return self.root / "preflight-tmp"

    @property
    def home_dir(self) -> Path:
        return self.root / "preflight-home"

    @property
    def log_dir(self) -> Path:
        return self.root / "preflight-logs"

    def user(self, owner_id: str) -> UserStorage:
        return UserStorage.for_owner(self.root, owner_id)

    def shared(self) -> SharedEngineStorage:
        return SharedEngineStorage.for_root(self.root)

    def ensure(self) -> PreflightSandbox:
        if not self.root.exists():
            self.root.mkdir(mode=0o700)
        if _is_link(self.root) or not self.root.is_dir():
            raise StoragePathViolation("预检沙箱目录无效")
        for directory in (
            self.cache_dir,
            self.temp_dir,
            self.home_dir,
            self.log_dir,
        ):
            _ensure_directory(directory, self.root)
        return self


def _create_chain(path: Path, root: Path) -> None:
    """Create missing levels one by one so every new directory is validated."""
    if not root.is_dir() or _is_link(root):
        raise StoragePathViolation("存储根目录无效")
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.exists():
            continue
        try:
            current.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            continue  # A concurrent creator won; the caller re-validates the chain.
        if os.name != "nt":
            current.chmod(0o700)


def _ensure_directory(path: Path, root: Path, *, create: bool = True) -> Path:
    _check_existing_chain(root, path)
    if path.exists():
        if _is_link(path) or not path.is_dir():
            raise StoragePathViolation("存储目录无效")
        return path
    if not create:
        raise ProjectDirectoryMissing("项目目录不存在")
    _create_chain(path, root)
    _check_existing_chain(root, path)
    if _is_link(path) or not path.is_dir():
        raise StoragePathViolation("存储目录无效")
    return path


def ensure_user_layout(storage: UserStorage) -> None:
    """Create only the managed configuration tree and the project container."""
    root = storage.data_root
    _ensure_directory(storage.users_dir, root)
    if not storage.home.exists():
        try:
            storage.home.mkdir()
        except FileExistsError:
            pass  # A concurrent creator won the race; validation below decides.
        else:
            if os.name != "nt":
                storage.home.chmod(0o700)
    _check_existing_chain(root, storage.home)
    if not storage.home.is_dir() or _is_link(storage.home):
        raise StoragePathViolation("用户目录无效")
    unexpected = {item.name for item in storage.home.iterdir()} - {
        "config",
        "project",
    }
    if unexpected:
        raise StoragePathViolation("用户目录包含未管理的条目")
    for directory in (
        storage.config_dir,
        storage.basic_memory_dir,
        storage.memora_dir,
        storage.history_root,
        storage.logs_dir,
        storage.runtime_dir,
        storage.project_root_dir,
    ):
        _ensure_directory(directory, root)


def ensure_shared_layout(storage: SharedEngineStorage) -> None:
    root = storage.data_root
    _ensure_directory(storage.root, root)
    for directory in (storage.config_dir, storage.main_root):
        _ensure_directory(directory, root)


def ensure_managed_directory(
    storage: UserStorage | SharedEngineStorage, path: Path
) -> Path:
    """Create or verify one managed directory below an explicit storage root."""
    return _ensure_directory(path, storage.data_root)


def _check_managed_file(path: Path, root: Path) -> None:
    """Reject a managed file that is a link or not a regular file."""
    _check_existing_chain(root, path.parent)
    if (path.exists() or _is_link(path)) and (_is_link(path) or not path.is_file()):
        raise StoragePathViolation("存储文件无效")


def prepare_engine_paths(storage: UserStorage | SharedEngineStorage) -> None:
    """Create the runtime-owned directories an engine process needs, safely."""
    for directory in (
        storage.logs_dir,
        storage.runtime_dir,
        storage.placeholder_dir,
    ):
        _ensure_directory(directory, storage.data_root)
    _check_managed_file(storage.log_file, storage.data_root)


def unmanaged_project_directories(
    storage: UserStorage, registered: set[str]
) -> list[str]:
    """Report entries under the Project container that no Project row claims.

    Reporting is strictly read-only: leftovers from a crash are surfaced so an
    operator can decide, never claimed or removed automatically.
    """
    base = storage.project_root_dir
    _check_existing_chain(storage.data_root, base)
    if not base.exists():
        return []
    if _is_link(base) or not base.is_dir():
        raise StoragePathViolation("项目目录无效")
    return sorted(
        entry.name for entry in base.iterdir() if entry.name not in registered
    )


def create_project_directory(storage: UserStorage, directory_name: str) -> Path:
    """Create a new Project directory exclusively, never claiming an existing one."""
    name = validate_directory_name(directory_name)
    key = compute_directory_key(name)
    target = storage.project_root(name)
    _check_existing_chain(storage.data_root, target)
    ensure_user_layout(storage)
    if target.exists() or _is_link(target):
        raise StorageConflict("项目目录已存在")
    try:
        entries = list(storage.project_root_dir.iterdir())
    except OSError as error:
        raise StorageConflict("无法检查项目目录占用") from error
    if any(compute_directory_key(entry.name) == key for entry in entries):
        raise StorageConflict("项目目录名已被占用")
    try:
        target.mkdir(exist_ok=False)
    except FileExistsError as error:
        raise StorageConflict("项目目录已存在") from error
    try:
        _check_existing_chain(storage.data_root, target)
        if target.resolve() != storage.project_root_dir.resolve() / name:
            raise StoragePathViolation("项目路径解析异常")
        if os.name != "nt":
            target.chmod(0o700)
    except Exception:
        with contextlib.suppress(OSError):
            target.rmdir()
        raise
    return target


def _initial_project_marker(storage: UserStorage) -> Path:
    """A private record proving the platform created the first project directory."""
    return storage.runtime_dir / "initial-project.json"


def ensure_initial_project_directory(storage: UserStorage, directory_name: str) -> Path:
    """Create the platform's own first project directory, resuming a retry.

    Only the installation path uses this: a user created project always goes
    through :func:`create_project_directory`, which never adopts an existing
    directory. Here a directory left by an interrupted installation is
    resumed, but only when the platform's own marker proves it created it, so
    a pre-existing empty directory is never silently claimed.
    """
    name = validate_directory_name(directory_name)
    target = storage.project_root(name)
    _check_existing_chain(storage.data_root, target)
    ensure_user_layout(storage)
    marker = _initial_project_marker(storage)
    owned = False
    if marker.exists():
        if _is_link(marker) or not marker.is_file():
            raise StoragePathViolation("初始化标记无效")
        try:
            owned = json.loads(marker.read_text("utf-8")).get("directory") == name
        except (OSError, ValueError):
            raise StoragePathViolation("初始化标记无效") from None
    if target.exists():
        if _is_link(target) or not target.is_dir():
            raise StoragePathViolation("项目目录无效")
        if not owned:
            # Nothing proves this directory belongs to this installation.
            raise StorageConflict("项目目录已存在")
        if any(target.iterdir()):
            raise StorageConflict("项目目录已存在")
        return target
    try:
        target.mkdir(exist_ok=False)
    except FileExistsError as error:
        raise StorageConflict("项目目录已存在") from error
    # The marker is written only after the directory exists, so a leftover
    # created by someone else can never be adopted by a retried installation.
    marker.parent.mkdir(parents=True, exist_ok=True)
    temporary = marker.with_name(f"{marker.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps({"directory": name}, ensure_ascii=False), encoding="utf-8"
        )
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(marker)
    finally:
        temporary.unlink(missing_ok=True)
    if os.name != "nt":
        target.chmod(0o700)
    return target


def project_directory_state(storage: UserStorage, directory_name: str) -> str:
    """Classify one managed Project directory without creating or claiming it."""
    try:
        name = validate_directory_name(directory_name)
        target = storage.project_root(name)
        _check_existing_chain(storage.data_root, target)
    except (ValueError, OSError):
        return "invalid"
    try:
        if _is_link(target):
            return "invalid"
        if target.is_dir():
            # Windows case-only renames leave both paths resolving to one
            # directory, so the exact on-disk entry name decides which side
            # exists; a same-key entry spelled differently means this side
            # has already moved away.
            entries = directory_entry_names(storage.project_root_dir, name)
            if len(entries) > 1:
                return "invalid"
            if not entries or entries[0] != name:
                return "missing"
            return "exists"
        if target.exists():
            return "invalid"
    except OSError:
        return "invalid"
    return "missing"


def directory_entry_names(root: Path, name: str) -> list[str]:
    """Return every on-disk entry sharing a normalized directory key."""
    key = compute_directory_key(name)
    return [
        entry.name
        for entry in root.iterdir()
        if compute_directory_key(entry.name) == key
    ]


def project_directory_occupied(
    storage: UserStorage, directory_name: str, *, ignore: str | None = None
) -> bool:
    """Return whether a managed directory name collides with an existing entry."""
    name = validate_directory_name(directory_name)
    key = compute_directory_key(name)
    root = storage.project_root_dir
    _check_existing_chain(storage.data_root, root)
    if not root.exists():
        return False
    if _is_link(root) or not root.is_dir():
        raise StoragePathViolation("项目目录无效")
    try:
        entries = list(root.iterdir())
    except OSError as error:
        raise StorageConflict("无法检查项目目录占用") from error
    for entry in entries:
        if entry.name == ignore and compute_directory_key(entry.name) == key:
            continue
        if compute_directory_key(entry.name) == key:
            return True
        if _is_link(entry):
            continue
    if ignore is not None and compute_directory_key(ignore) == key:
        return False
    target = storage.project_root(name)
    try:
        if _is_link(target) or target.exists():
            return True
    except OSError as error:
        raise StorageConflict("无法检查项目目录占用") from error
    return False


def candidate_directories(storage: UserStorage) -> list[str]:
    """List only real, valid direct child directories, never following links."""
    root = storage.project_root_dir
    _check_existing_chain(storage.data_root, root)
    if not root.exists():
        return []
    if _is_link(root) or not root.is_dir():
        raise StoragePathViolation("项目目录无效")
    result: list[str] = []
    try:
        entries = list(os.scandir(root))
    except OSError as error:
        raise StorageConflict("无法扫描项目目录") from error
    for entry in entries:
        path = Path(entry.path)
        try:
            if _is_link(path) or not entry.is_dir(follow_symlinks=False):
                continue
            validate_directory_name(entry.name)
        except (OSError, ValueError):
            continue
        result.append(entry.name)
    return sorted(result)


def candidate_directory_manifest(storage: UserStorage, name: str) -> str | None:
    """Hash one existed direct child only if it is still the exact safe directory."""
    try:
        if project_directory_state(storage, name) != "exists":
            return None
        path = storage.project_root(validate_directory_name(name))
        if path.parent != storage.project_root_dir:
            return None
        if _is_link(path) or not path.is_dir():
            return None
        return directory_manifest(path)
    except (OSError, ValueError):
        return None


def manifest_root_identity(manifest: str) -> tuple[int, int] | None:
    """Return the filesystem identity of the directory proven by a manifest."""
    try:
        value = json.loads(manifest)
        root = value.get("root") if isinstance(value, dict) else None
        if (
            isinstance(root, list)
            and len(root) == 2
            and all(
                isinstance(part, int) and not isinstance(part, bool) for part in root
            )
        ):
            return root[0], root[1]
    except (TypeError, ValueError):
        return None
    return None


def directory_root_identity(path: Path) -> tuple[int, int] | None:
    """Return the current identity of a directory without following links."""
    try:
        root = Path(path)
        if _is_link(root) or not root.is_dir():
            return None
        info = root.stat(follow_symlinks=False)
    except OSError:
        return None
    return info.st_dev, info.st_ino


_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _stat_is_link(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if os.name == "nt":
        return bool(
            getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
        )
    return False


def _same_file_identity(first: os.stat_result, second: os.stat_result) -> bool:
    if not first.st_ino or not second.st_ino:
        return False
    return os.path.samestat(first, second)


def directory_manifest(path: Path) -> str:
    """Hash every regular file and record every directory without following links."""
    root = Path(path)
    try:
        identity = os.stat(root, follow_symlinks=False)
    except OSError as error:
        raise StoragePathViolation("项目目录无效") from error
    if _stat_is_link(identity) or not stat.S_ISDIR(identity.st_mode):
        raise StoragePathViolation("项目目录无效")
    files: list[dict[str, object]] = []
    directories: list[str] = []
    # Use an explicit stack to avoid Python recursion limits while preserving
    # os.walk depth-first pre-order and sorted directory/file ordering.
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory_path, rel_dir = stack.pop()
        try:
            dir_info = os.stat(directory_path, follow_symlinks=False)
        except OSError as error:
            raise StorageConflict("项目目录扫描失败") from error
        if _stat_is_link(dir_info) or not stat.S_ISDIR(dir_info.st_mode):
            raise StoragePathViolation("项目目录包含符号链接、联接点或文件")
        try:
            with os.scandir(directory_path) as iterator:
                entries = list(iterator)
        except OSError as error:
            # An incomplete manifest must never be accepted as ownership proof.
            raise StorageConflict("项目目录扫描失败") from error
        subdirs: list[tuple[str, Path]] = []
        regfiles: list[tuple[str, Path]] = []
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as error:
                raise StorageConflict("项目目录扫描失败") from error
            if _stat_is_link(info):
                raise StoragePathViolation("项目目录包含符号链接或联接点")
            if stat.S_ISDIR(info.st_mode):
                subdirs.append((entry.name, Path(entry.path)))
            elif stat.S_ISREG(info.st_mode):
                regfiles.append((entry.name, Path(entry.path)))
            else:
                raise StoragePathViolation("项目目录包含无法识别的条目")
        regfiles.sort(key=lambda item: item[0])
        for name, file_path in regfiles:
            try:
                before_info = os.stat(file_path, follow_symlinks=False)
            except OSError as error:
                raise StorageConflict("项目目录扫描失败") from error
            if _stat_is_link(before_info) or not stat.S_ISREG(before_info.st_mode):
                raise StoragePathViolation("项目目录包含符号链接或非普通文件")
            digest = hashlib.sha256()
            size = 0
            with file_path.open("rb") as handle:
                opened_info = os.fstat(handle.fileno())
                if not stat.S_ISREG(opened_info.st_mode):
                    raise StoragePathViolation("项目目录包含符号链接或非普通文件")
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
                    size += len(chunk)
                if size != opened_info.st_size:
                    raise StorageConflict("扫描时文件大小发生变化")
            # Re-check the path after close so renames or replacements made
            # during/after reading never enter a trusted manifest.
            try:
                after_info = os.stat(file_path, follow_symlinks=False)
            except OSError as error:
                raise StorageConflict("扫描时文件已变更或移除") from error
            if _stat_is_link(after_info) or not stat.S_ISREG(after_info.st_mode):
                raise StoragePathViolation("项目目录包含符号链接或非普通文件")
            if after_info.st_size != size or not _same_file_identity(
                opened_info, after_info
            ):
                raise StorageConflict("扫描时文件已被替换或修改")
            rel_path = f"{rel_dir}/{name}" if rel_dir else name
            files.append(
                {
                    "path": rel_path,
                    "sha256": digest.hexdigest(),
                    "size": size,
                }
            )
        subdirs.sort(key=lambda item: item[0])
        for name, subdir_path in reversed(subdirs):
            child_rel = f"{rel_dir}/{name}" if rel_dir else name
            directories.append(child_rel)
            stack.append((subdir_path, child_rel))

    if not os.path.samestat(identity, os.stat(root, follow_symlinks=False)):
        raise StorageConflict("扫描时项目目录已被替换")
    return json.dumps(
        {
            "root": [identity.st_dev, identity.st_ino],
            "directories": sorted(directories),
            "files": files,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def relocation_matches(
    storage: UserStorage,
    expected: str,
    other: str,
    temporary: str | None,
    manifest: str | None,
) -> bool:
    """Prove the original directory is at one endpoint and nowhere else."""

    def endpoints_match() -> bool:
        if project_directory_state(storage, expected) != "exists":
            return False
        # Check actual entries even on case-sensitive filesystems. A spelling
        # equivalent to a vacant endpoint must not get mistaken for absence.
        for name in (other, temporary):
            if name is None:
                continue
            if name == expected or project_directory_state(storage, name) != "missing":
                return False
            if compute_directory_key(name) != compute_directory_key(
                expected
            ) and directory_entry_names(storage.project_root_dir, name):
                return False
        return True

    try:
        return (
            bool(manifest)
            and endpoints_match()
            and directory_manifest(storage.project_root(expected)) == manifest
            and endpoints_match()
        )
    except (OSError, ValueError):
        return False


def _renameat2_noreplace(source: Path, target: Path) -> None:
    """Linux renameat2 with RENAME_NOREPLACE; raises OSError when unsupported."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    at_fdcwd = -100
    result = renameat2(
        at_fdcwd,
        os.fsencode(str(source)),
        at_fdcwd,
        os.fsencode(str(target)),
        1,  # RENAME_NOREPLACE
    )
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _exclusive_rename(source_path: Path, target_path: Path) -> None:
    """Atomically move a directory without ever replacing an existing entry.

    On Linux, ``os.rename`` would silently replace an empty target directory,
    which violates the no-overwrite contract. Use ``renameat2`` with
    ``RENAME_NOREPLACE`` and refuse the move when the platform or filesystem
    cannot provide that guarantee. Windows rename never replaces a directory.
    """
    source, target = Path(source_path), Path(target_path)
    if os.name == "nt":
        # Windows rename never replaces an existing directory.
        try:
            os.rename(source, target)
        except FileExistsError as error:
            raise StorageConflict("项目目录已存在") from error
        except OSError as error:
            raise StorageConflict("项目目录改名失败") from error
        return
    # POSIX rename may replace an empty target directory, so require an
    # atomic RENAME_NOREPLACE. If the platform/filesystem cannot provide it,
    # refuse the move instead of risking a race.
    try:
        _renameat2_noreplace(source, target)
    except OSError as error:
        if error.errno in {errno.EEXIST, errno.ENOTEMPTY}:
            raise StorageConflict("项目目录已存在") from error
        if error.errno in {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}:
            raise StorageCapabilityUnavailable("平台不支持原子排他改名") from error
        raise StorageConflict("项目目录改名失败") from error


def _require_vacant(target_path: Path) -> None:
    """Refuse a rename whose target exists as any entry, including case-insensitive matches."""
    target = Path(target_path)
    target_key = compute_directory_key(target.name)
    if _is_link(target) or target.exists():
        raise StorageConflict("项目目录已存在")
    parent = target.parent
    try:
        if any(
            compute_directory_key(entry.name) == target_key
            for entry in parent.iterdir()
        ):
            raise StorageConflict("项目目录名已被占用")
    except OSError as error:
        raise StorageConflict("无法检查项目目录占用") from error


def rename_project_directory(
    storage: UserStorage,
    source_name: str,
    target_name: str,
    *,
    temporary_name: str | None = None,
) -> Path:
    """Move one managed Project directory on the same volume without overwriting.

    Case-only renames always traverse a task-exclusive temporary name so the
    operation is visible as two ordinary same-volume renames. Existing entries
    are never replaced or claimed.
    """
    source = validate_directory_name(source_name)
    target = validate_directory_name(target_name)
    source_key = compute_directory_key(source)
    target_key = compute_directory_key(target)
    root = storage.project_root_dir
    ensure_user_layout(storage)
    _check_existing_chain(storage.data_root, root)
    if _is_link(root) or not root.is_dir():
        raise StoragePathViolation("项目目录无效")
    source_path = storage.project_root(source)
    target_path = storage.project_root(target)
    _check_existing_chain(storage.data_root, source_path)
    _check_existing_chain(storage.data_root, target_path)
    if _is_link(source_path) or not source_path.is_dir():
        raise ProjectDirectoryMissing("项目目录不存在")
    try:
        entries = list(root.iterdir())
    except OSError as error:
        raise StorageConflict("无法检查项目目录占用") from error
    occupied_keys = {compute_directory_key(entry.name): entry.name for entry in entries}
    if source not in {entry.name for entry in entries}:
        raise ProjectDirectoryMissing("项目目录不存在")
    if source == target:
        return source_path
    if target_key != source_key:
        _require_vacant(target_path)
        _exclusive_rename(source_path, target_path)
    else:
        if temporary_name is None or temporary_name in (source, target):
            raise StorageConflict("大小写改名缺少独立的临时目录名")
        temporary = validate_directory_name(temporary_name)
        temporary_key = compute_directory_key(temporary)
        if temporary_key in occupied_keys or _is_link(storage.project_root(temporary)):
            raise StorageConflict("临时目录名已被占用")
        temporary_path = storage.project_root(temporary)
        _check_existing_chain(storage.data_root, temporary_path)
        _require_vacant(temporary_path)
        _exclusive_rename(source_path, temporary_path)
        try:
            _require_vacant(target_path)
            _exclusive_rename(temporary_path, target_path)
        except StorageConflict:
            # Put the project back so the task records an intact source.
            with contextlib.suppress(StorageConflict):
                _exclusive_rename(temporary_path, source_path)
            raise
    _check_existing_chain(storage.data_root, target_path)
    if _is_link(target_path) or not target_path.is_dir():
        raise StoragePathViolation("项目目录改名后状态异常")
    return target_path


def resolve_project_root(
    storage: UserStorage,
    *,
    project_id: str,
    directory_name: str,
    directory_key: str,
    root_path: str,
) -> Path:
    """Verify persisted directory fields and return an existing safe Project root."""
    _canonical_uuid(project_id, label="项目标识")
    name = validate_directory_name(directory_name)
    if not isinstance(directory_key, str) or directory_key != compute_directory_key(
        name
    ):
        raise StoragePathViolation("项目目录键与目录名不一致")
    expected = storage.project_root(name)
    raw = _absolute_path(root_path, label="项目根目录")
    if raw.name != name:
        raise StoragePathViolation("项目根目录名称与目录字段不一致")
    expected_parent = os.path.normcase(os.path.normpath(str(storage.project_root_dir)))
    raw_parent = os.path.normcase(os.path.normpath(str(raw.parent)))
    if raw_parent != expected_parent:
        raise StoragePathViolation("项目根目录不属于该用户的项目目录")
    _check_existing_chain(storage.data_root, raw)
    if not raw.exists():
        raise ProjectDirectoryMissing("项目目录不存在")
    if _is_link(raw) or not raw.is_dir():
        raise StoragePathViolation("项目目录不能是符号链接、联接点或文件")
    # Compare the recorded path with the derived one *before* resolving: two
    # resolved paths would agree even when the recorded directory is a
    # replacement that points somewhere else.
    if os.path.normcase(os.path.normpath(str(raw))) != os.path.normcase(
        os.path.normpath(str(expected))
    ):
        raise StoragePathViolation("项目根目录与目录字段不一致")
    resolved = raw.resolve()
    if os.name == "nt" and resolved.name != name:
        # A case-only external rename still resolves on Windows. Treat the
        # previous spelling as missing just like the storage diagnostics do.
        raise ProjectDirectoryMissing("项目目录已改名")
    if os.path.normcase(str(resolved)) != os.path.normcase(str(expected.resolve())):
        raise StoragePathViolation("项目目录解析到未授权位置")
    return resolved
