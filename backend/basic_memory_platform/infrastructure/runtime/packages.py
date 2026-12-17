"""Read isolated package metadata and stream only safe installation events."""

import asyncio
import os
import re
import sys
import time
from importlib.metadata import Distribution
from pathlib import Path
from typing import Protocol

import httpx
from packaging.version import Version
from pydantic import BaseModel, ValidationError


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


class FileInfo(BaseModel):
    yanked: bool = False


class Index(BaseModel):
    releases: dict[str, list[FileInfo]]


def runtime_python(data_root: Path) -> Path:
    return (
        data_root
        / "basic-memory-runtime"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )


def _sites(env: Path) -> list[Path]:
    if os.name == "nt":
        return [env / "Lib" / "site-packages"]
    return list((env / "lib").glob("python*/site-packages"))


def _version(data_root: Path) -> str | None:
    """Read dist-info without starting pip or decoding localized console text."""
    python = runtime_python(data_root)
    if not python.is_file():
        return None
    env = python.parent.parent
    versions = set()
    for site in _sites(env):
        for dist in site.glob("basic_memory-*.dist-info"):
            try:
                metadata = Distribution.at(dist).metadata
                if metadata.get("Name", "").lower().replace("_", "-") == "basic-memory":
                    versions.add(Version(metadata.get("Version", "")))
            except (OSError, ValueError):
                continue
    return str(max(versions)) if versions else None


async def installed_version(data_root: Path) -> str | None:
    return await asyncio.to_thread(_version, data_root)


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
    current = await installed_version(data_root)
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
    for site in _sites(env):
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
    python = runtime_python(root)
    progress("environment", "")
    if not python.is_file():
        await _run(
            [sys.executable, "-m", "venv", str(python.parent.parent)], progress, 120
        )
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
    installed = await installed_version(root)
    if installed != version:
        raise InstallError("verification_failed")
    return installed
