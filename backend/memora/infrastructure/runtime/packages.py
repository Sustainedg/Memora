"""Read isolated package metadata and stream only safe installation events."""

import asyncio
import contextlib
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx
from packaging.version import Version
from pydantic import BaseModel, ValidationError

from memora.infrastructure import environment
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    StoragePathViolation,
)
from memora.infrastructure.runtime.environments import (
    PINNED_ENGINE_VERSION,
    RuntimeSelectionInvalid,
    active_environment,
    environment_python,
    environment_version,
    new_pointer,
    pinned_engine_version,
    runtime_python,
    sites,
    write_pointer,
)

__all__ = [
    "CandidateEnvironment",
    "Catalog",
    "InstallError",
    "PINNED_ENGINE_VERSION",
    "Progress",
    "environment_python",
    "environment_version",
    "install_candidate",
    "install_package",
    "installed_version",
    "installation_status",
    "pip_event",
    "pinned_engine_version",
    "releases",
    "runtime_python",
]

#: Stop an install only after this many seconds without output or written packages.
DEFAULT_INSTALL_IDLE_TIMEOUT = 300
#: Absolute safety ceiling for one install command; 0 disables the ceiling.
DEFAULT_INSTALL_MAX_TIMEOUT = 7200
#: Creating an empty virtual environment is a bounded local step.
VENV_CREATE_TIMEOUT = 180
#: How often the write observer checks for newly written distributions.
WRITE_POLL_INTERVAL = 2.0
PIP_TIMEOUT_ARGS = ("--timeout", "60", "--retries", "5")


def _int_environment(name: str, default: int, *, minimum: int = 0) -> int:
    raw = environment.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


def install_idle_timeout() -> int:
    """Seconds without progress before an install is treated as stalled."""
    return _int_environment(
        "ENGINE_INSTALL_IDLE_TIMEOUT", DEFAULT_INSTALL_IDLE_TIMEOUT, minimum=30
    )


def install_max_timeout() -> int:
    """Absolute install ceiling in seconds; zero means idle-only."""
    return _int_environment(
        "ENGINE_INSTALL_TIMEOUT", DEFAULT_INSTALL_MAX_TIMEOUT, minimum=0
    )


def _child_environment(overrides: dict[str, str] | None) -> dict[str, str]:
    child = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    }
    if overrides:
        child.update(overrides)
    return child


def _pip_environment(layout: RuntimeEnvironments) -> dict[str, str]:
    """Per-command pip environment; never mutates the platform process."""
    overrides: dict[str, str] = {}
    if not os.environ.get("PIP_CACHE_DIR"):
        try:
            overrides["PIP_CACHE_DIR"] = str(layout.ensure_pip_cache_dir())
        except (StoragePathViolation, OSError) as error:
            raise InstallError("environment_failed") from error
    if not os.environ.get("PIP_INDEX_URL"):
        index = environment.get("ENGINE_PIP_INDEX_URL")
        if index and index.strip():
            overrides["PIP_INDEX_URL"] = index.strip()
    proxy = environment.get("UPDATE_PROXY")
    if (
        proxy
        and proxy.strip()
        and not any(
            os.environ.get(name)
            for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
        )
    ):
        overrides["HTTPS_PROXY"] = proxy.strip()
        overrides["HTTP_PROXY"] = proxy.strip()
    return overrides


class Progress(Protocol):
    def __call__(
        self, stage: str, package: str, completed: int = 0, total: int = 0
    ) -> None: ...


class InstallError(Exception):
    """Public, sanitized error code."""


class Catalog(BaseModel):
    installed: bool
    version: str | None
    latest_version: str | None
    versions: list[str]
    update_available: bool
    selection_error: str | None = None


class FileInfo(BaseModel):
    yanked: bool = False


class Index(BaseModel):
    releases: dict[str, list[FileInfo]]


async def installed_version(data_root: Path) -> str | None:
    def read() -> str | None:
        selection = active_environment(data_root)
        if not selection.python.is_file():
            return None
        return environment_version(selection.root)

    return await asyncio.to_thread(read)


async def releases() -> list[str]:
    try:
        async with asyncio.timeout(10), httpx.AsyncClient(timeout=8) as client:
            response = await client.get("https://pypi.org/pypi/basic-memory/json")
            response.raise_for_status()
            index = Index.model_validate_json(response.content)
        valid = [
            v
            for v, files in index.releases.items()
            if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v)
            and len(v) <= 32
            and any(not f.yanked for f in files)
        ]
        return sorted(valid, key=Version, reverse=True)[:30]
    except (httpx.HTTPError, TimeoutError, ValidationError, ValueError):
        return []


async def installation_status(
    data_root: Path, *, local_only: bool = False
) -> dict[str, object]:
    """Administrator catalog in pinned mode; never reaches out to PyPI."""
    del local_only
    selection_error: str | None = None
    try:
        current = await installed_version(data_root)
    except RuntimeSelectionInvalid:
        current = None
        selection_error = "invalid_runtime_pointer"
    pinned = pinned_engine_version()
    return Catalog(
        installed=bool(current),
        version=current,
        latest_version=pinned,
        versions=[pinned],
        update_available=bool(current and current != pinned),
        selection_error=selection_error,
    ).model_dump()


def pip_event(line: str) -> tuple[str, str] | None:
    """Never send full lines, filesystem locations or index URLs to clients."""
    if line.startswith("Installing collected packages:"):
        return ("installing", "")
    for prefix in (
        "Collecting ",
        "Downloading ",
        "Using cached ",
        "Building wheel for ",
    ):
        if line.startswith(prefix):
            match = re.match(
                r"([a-zA-Z0-9][a-zA-Z0-9_.-]{0,99})(?=[\s=<>!~\[(]|$)",
                line[len(prefix) :],
            )
            if match:
                return (
                    "resolving" if prefix == "Collecting " else "preparing",
                    match[1],
                )
    return None


def _name(name: str) -> str:
    return re.sub("[-_.]+", "-", name.strip().lower())


def _written(env: Path, planned: set[str], started: int) -> int:
    """Count only planned distributions with RECORD written during this invocation."""
    seen = set()
    for site in sites(env):
        for info in site.glob("*.dist-info"):
            name = _name(info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            try:
                if name in planned and (info / "RECORD").stat().st_mtime_ns >= started:
                    seen.add(name)
            except OSError:
                continue
    return len(seen)


async def _observe_writes(
    env: Path,
    planned: set[str],
    started: int,
    progress: Progress,
    touch: Callable[[], None],
) -> None:
    last = 0
    while True:
        await asyncio.sleep(WRITE_POLL_INTERVAL)
        count = await asyncio.to_thread(_written, env, planned, started)
        if count > last:
            touch()
            progress("installing", "", count, len(planned))
            last = count


async def _run(
    command: list[str],
    progress: Progress,
    *,
    idle_timeout: int,
    max_timeout: int | None = None,
    env_overrides: dict[str, str] | None = None,
) -> None:
    started = time.time_ns()
    observer: asyncio.Task[None] | None = None
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=_child_environment(env_overrides),
    )
    assert process.stdout is not None
    loop = asyncio.get_running_loop()
    started_at = last_activity = loop.time()
    code = "process_failed"

    def touch() -> None:
        nonlocal last_activity
        last_activity = loop.time()

    def remaining_total() -> float | None:
        if not max_timeout or max_timeout <= 0:
            return None
        return max_timeout - (loop.time() - started_at)

    def check_limits() -> None:
        total_left = remaining_total()
        if total_left is not None and total_left <= 0:
            raise InstallError("timeout")
        if loop.time() - last_activity >= idle_timeout:
            raise InstallError("idle_timeout")

    async def wait_for_exit() -> int:
        while True:
            if process.returncode is not None:
                return process.returncode
            check_limits()
            total_left = remaining_total()
            idle_left = idle_timeout - (loop.time() - last_activity)
            window = 15.0
            if idle_left > 0:
                window = min(window, idle_left)
            if total_left is not None and total_left > 0:
                window = min(window, total_left)
            try:
                return await asyncio.wait_for(process.wait(), timeout=max(0.01, window))
            except TimeoutError:
                continue

    try:
        buffer = b""
        stream = process.stdout
        while True:
            check_limits()
            total_left = remaining_total()
            idle_left = idle_timeout - (loop.time() - last_activity)
            window = 15.0
            if idle_left > 0:
                window = min(window, idle_left)
            if total_left is not None and total_left > 0:
                window = min(window, total_left)
            try:
                chunk = await asyncio.wait_for(
                    stream.read(8192), timeout=max(0.01, window)
                )
            except TimeoutError:
                continue
            if not chunk:
                break
            touch()
            lines = (buffer + chunk).split(b"\n")
            buffer = lines.pop()[-8192:]
            for raw in lines:
                line = raw.decode("utf-8", errors="replace").strip()
                event = pip_event(line)
                if event and event[0] == "installing" and observer is None:
                    planned = {
                        _name(name)
                        for name in line.partition(":")[2].split(",")
                        if name.strip()
                    }
                    progress("installing", "", 0, len(planned))
                    observer = asyncio.create_task(
                        _observe_writes(
                            Path(command[0]).parent.parent,
                            planned,
                            started,
                            progress,
                            touch,
                        )
                    )
                elif event and observer is None:
                    progress(*event)
                if "No space left" in line or "WinError 112" in line:
                    code = "disk"
                elif "Permission denied" in line or "WinError 5" in line:
                    code = "permission"
                elif "No matching distribution" in line:
                    code = "incompatible"
                elif "ConnectionError" in line or "TimeoutError" in line:
                    code = "network"
        if await wait_for_exit():
            raise InstallError(code)
    finally:
        if observer is not None:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        with contextlib.suppress(BaseException):
            await process.wait()


async def install_package(root: Path, version: str, progress: Progress) -> str:
    try:
        selection = await asyncio.to_thread(active_environment, root)
    except RuntimeSelectionInvalid as error:
        # An untrusted pointer must never be bypassed by creating the legacy
        # environment: that would silently change which interpreter runs.
        raise InstallError("runtime_selection_invalid") from error
    python = selection.python
    layout = RuntimeEnvironments.for_root(root)
    progress("environment", "")
    if not python.is_file():
        await _run(
            [sys.executable, "-m", "venv", str(selection.root)],
            progress,
            idle_timeout=VENV_CREATE_TIMEOUT,
            max_timeout=VENV_CREATE_TIMEOUT,
        )
    pip_env = _pip_environment(layout)
    idle_timeout = install_idle_timeout()
    max_timeout = install_max_timeout() or None
    progress("resolving", "basic-memory")
    await _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-input",
            "--disable-pip-version-check",
            "--progress-bar",
            "off",
            *PIP_TIMEOUT_ARGS,
            "--upgrade",
            f"basic-memory=={version}",
        ],
        progress,
        idle_timeout=idle_timeout,
        max_timeout=max_timeout,
        env_overrides=pip_env,
    )
    progress("verifying", "")
    installed = await asyncio.to_thread(environment_version, selection.root)
    if installed != version:
        raise InstallError("verification_failed")
    if not selection.legacy and not selection.bundled and selection.environment_id:
        # Upgrading the active environment in place keeps the pointer and the
        # installed package consistent; nothing else is switched by this path.
        await asyncio.to_thread(
            write_pointer, root, new_pointer(selection.environment_id, installed)
        )
    return installed


@dataclass(frozen=True)
class CandidateEnvironment:
    """One isolated candidate runtime, created at its final path."""

    environment_id: str
    root: Path
    python: Path
    version: str


async def install_candidate(
    data_root: Path, version: str, progress: Progress
) -> CandidateEnvironment:
    """Create a fresh candidate environment without touching the active one."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or len(version) > 32:
        raise InstallError("invalid_version")
    try:
        layout = RuntimeEnvironments.for_root(data_root)
        layout.ensure_environments_root()
    except (StoragePathViolation, OSError) as error:
        raise InstallError("environment_failed") from error
    environment_id = str(uuid4())
    try:
        env_root = layout.environment_root(environment_id)
    except (StoragePathViolation, ValueError) as error:
        raise InstallError("environment_failed") from error
    if env_root.exists() or env_root.is_symlink():
        raise InstallError("environment_conflict")
    attempted = False
    try:
        progress("environment", "")
        attempted = True
        await _run(
            [sys.executable, "-m", "venv", str(env_root)],
            progress,
            idle_timeout=VENV_CREATE_TIMEOUT,
            max_timeout=VENV_CREATE_TIMEOUT,
        )
        python = environment_python(env_root)
        if not python.is_file():
            raise InstallError("environment_failed")
        pip_env = _pip_environment(layout)
        idle_timeout = install_idle_timeout()
        max_timeout = install_max_timeout() or None
        progress("resolving", "basic-memory")
        await _run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-input",
                "--disable-pip-version-check",
                "--progress-bar",
                "off",
                *PIP_TIMEOUT_ARGS,
                f"basic-memory=={version}",
            ],
            progress,
            idle_timeout=idle_timeout,
            max_timeout=max_timeout,
            env_overrides=pip_env,
        )
        progress("verifying", "")
        installed = await asyncio.to_thread(environment_version, env_root)
        if installed != version:
            raise InstallError("verification_failed")
        return CandidateEnvironment(environment_id, env_root, python, installed)
    except BaseException:
        if attempted and env_root.parent == layout.environments_root:
            await asyncio.to_thread(shutil.rmtree, env_root, ignore_errors=True)
        raise
