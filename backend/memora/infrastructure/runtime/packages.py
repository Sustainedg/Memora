"""Read isolated package metadata and stream only safe installation events."""

import asyncio
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx
from packaging.version import Version
from pydantic import BaseModel, ValidationError

from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    StoragePathViolation,
)
from memora.infrastructure.runtime.environments import (
    RuntimeSelectionInvalid,
    active_environment,
    environment_python,
    environment_version,
    new_pointer,
    runtime_python,
    sites,
    write_pointer,
)

__all__ = [
    "CandidateEnvironment",
    "Catalog",
    "InstallError",
    "Progress",
    "environment_python",
    "environment_version",
    "install_candidate",
    "install_package",
    "installed_version",
    "installation_status",
    "pip_event",
    "releases",
    "runtime_python",
]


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
    selection_error: str | None = None
    try:
        current = await installed_version(data_root)
    except RuntimeSelectionInvalid:
        current = None
        selection_error = "invalid_runtime_pointer"
    options = [] if local_only else await releases()
    latest = options[0] if options else None
    return Catalog(
        installed=bool(current),
        version=current,
        latest_version=latest,
        versions=options,
        update_available=bool(
            current and latest and Version(latest) > Version(current)
        ),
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
    env: Path, planned: set[str], started: int, progress: Progress
) -> None:
    last = 0
    while True:
        await asyncio.sleep(2)
        count = await asyncio.to_thread(_written, env, planned, started)
        if count > last:
            progress("installing", "", count, len(planned))
            last = count


async def _run(command: list[str], progress: Progress, timeout_seconds: int) -> None:
    started = time.time_ns()
    observer: asyncio.Task[None] | None = None
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
    )
    assert process.stdout is not None
    code = "process_failed"
    try:
        async with asyncio.timeout(timeout_seconds):
            buffer = b""
            while chunk := await process.stdout.read(8192):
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
            if await process.wait():
                raise InstallError(code)
    finally:
        if observer is not None:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)
        if process.returncode is None:
            process.kill()
            await process.wait()


async def install_package(root: Path, version: str, progress: Progress) -> str:
    try:
        selection = await asyncio.to_thread(active_environment, root)
    except RuntimeSelectionInvalid as error:
        # An untrusted pointer must never be bypassed by creating the legacy
        # environment: that would silently change which interpreter runs.
        raise InstallError("runtime_selection_invalid") from error
    python = selection.python
    progress("environment", "")
    if not python.is_file():
        await _run([sys.executable, "-m", "venv", str(selection.root)], progress, 120)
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
            "--upgrade",
            f"basic-memory=={version}",
        ],
        progress,
        900,
    )
    progress("verifying", "")
    installed = await asyncio.to_thread(environment_version, selection.root)
    if installed != version:
        raise InstallError("verification_failed")
    if not selection.legacy:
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
        await _run([sys.executable, "-m", "venv", str(env_root)], progress, 120)
        python = environment_python(env_root)
        if not python.is_file():
            raise InstallError("environment_failed")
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
                f"basic-memory=={version}",
            ],
            progress,
            900,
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
