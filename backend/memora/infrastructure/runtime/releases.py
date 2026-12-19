"""Platform releases: detection, download, unpacking and in-place restart.

The platform is published as a wheel that bundles the built frontend, so one
file carries a complete version. A new version is detected from the GitHub
Releases of the project repository, downloaded, verified against a SHA256
digest and unpacked into the data directory, which keeps it alive across
container recreation.

The active release is recorded in a JSON pointer inside the data directory.
Coda uses a ``current`` symlink for the same purpose, but symlinks are not
reliable on Windows, so the pointer is a portable file instead.

Restarting replaces the running process image, which keeps the process id
(so a container keeps its PID 1 and a service manager keeps watching the
same process) and applies the new code without a redeploy.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from memora.infrastructure import environment

logger = logging.getLogger(__name__)

#: Default publishing repository. Private deployments point ``MEMORA_UPDATE_REPO``
#: at their own fork.
DEFAULT_REPO = "Sustainedg/Memora"

#: GitHub API root. GitHub Enterprise overrides it with ``MEMORA_UPDATE_GITHUB_API``.
DEFAULT_API_BASE = "https://api.github.com"

#: The distribution name inside the wheel and on PyPI.
PACKAGE = "memora"

#: The distribution name used before the rename. A release published before
#: Memora carries this package inside its wheel, and the platform must still
#: be able to start it again when an administrator rolls back to it.
LEGACY_PACKAGE = "basic_memory_platform"

CHECK_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(600.0, connect=10.0, read=120.0)

#: A wheel with the bundled frontend is a few megabytes; the cap only exists
#: to stop a runaway download.
MAX_ASSET_BYTES = 256 * 1024 * 1024

#: Upper bound for the number of entries inside a wheel.
MAX_ARCHIVE_FILES = 20_000

#: Upper bound for the output read from a child process.
MAX_OUTPUT_BYTES = 64 * 1024

#: Version tags look like ``v0.2.0`` or ``0.2.0``.
_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")

#: Seconds the HTTP response needs before the process is replaced.
RESTART_DELAY = 1.0

#: Seconds the replacement process waits on Windows so the old process has
#: released the listening port.
WINDOWS_START_DELAY = 2.0


class ReleaseError(Exception):
    """A sanitized failure reason that may be shown to an administrator."""


@dataclass(frozen=True)
class Release:
    """One installable platform release."""

    tag: str
    version: str
    title: str
    notes: str
    published_at: str
    asset_url: str
    asset_name: str
    asset_size: int
    sha256: str | None

    def summary(self) -> dict[str, object]:
        return {
            "tag": self.tag,
            "version": self.version,
            "title": self.title,
            "notes": self.notes,
            "published_at": self.published_at,
            "asset_size": self.asset_size,
        }


@dataclass(frozen=True)
class Pointer:
    """The release the platform should be running."""

    version: str
    path: str
    updated_at: str


def repo_slug() -> str:
    """The ``owner/repo`` that publishes platform releases."""
    return (environment.get("UPDATE_REPO") or "").strip() or DEFAULT_REPO


def api_base() -> str:
    """The GitHub API root without a trailing slash."""
    return (
        (environment.get("UPDATE_GITHUB_API") or "").strip() or DEFAULT_API_BASE
    ).rstrip("/")


def _client_kwargs() -> dict[str, Any]:
    """Client options shared by every outgoing request.

    ``MEMORA_UPDATE_PROXY`` routes the release traffic through a proxy. The
    usual ``HTTPS_PROXY`` environment variable keeps working because httpx
    trusts the environment by default.
    """
    kwargs: dict[str, Any] = {"follow_redirects": True}
    proxy = (environment.get("UPDATE_PROXY") or "").strip()
    if proxy:
        kwargs["proxy"] = proxy
    return kwargs


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = (environment.get("UPDATE_GITHUB_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def normalize_version(tag: str) -> str | None:
    """``v0.2.0`` → ``0.2.0``; anything that is not a version tag is None."""
    match = _VERSION_RE.match(tag or "")
    return match.group(1) if match else None


def _text(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _asset(items: object, version: str) -> tuple[str, str, int] | None:
    """Pick the wheel of a release: the exact name first, any wheel second."""
    if not isinstance(items, list):
        return None
    preferred = f"{PACKAGE}-{version}-py3-none-any.whl"
    fallback: tuple[str, str, int] | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        url = item.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        if not name.endswith(".whl"):
            continue
        size = item.get("size")
        entry = (name, url, size if isinstance(size, int) else 0)
        if name == preferred:
            return entry
        if fallback is None:
            fallback = entry
    return fallback


def _digest_from_notes(notes: str) -> str | None:
    """Read ``sha256: <hex>`` from the release description."""
    match = re.search(r"sha256\s*[:：]\s*([0-9a-fA-F]{64})", notes or "")
    return match.group(1).lower() if match else None


def parse_release(data: dict[str, object]) -> Release | None:
    """Turn a GitHub release document into an installable release."""
    tag = _text(data, "tag_name")
    version = normalize_version(tag)
    if version is None:
        return None
    asset = _asset(data.get("assets"), version)
    if asset is None:
        return None
    name, url, size = asset
    notes = _text(data, "body")
    return Release(
        tag=tag,
        version=version,
        title=_text(data, "name") or tag,
        notes=notes,
        published_at=_text(data, "published_at"),
        asset_url=url,
        asset_name=name,
        asset_size=size,
        sha256=_digest_from_notes(notes),
    )


async def _release_json(url: str) -> dict[str, object]:
    try:
        async with httpx.AsyncClient(
            timeout=CHECK_TIMEOUT, headers=_headers(), **_client_kwargs()
        ) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as error:
        raise ReleaseError(f"访问 GitHub 失败：{type(error).__name__}") from None
    except ValueError:
        raise ReleaseError("GitHub 返回了无法解析的数据") from None
    if not isinstance(data, dict):
        raise ReleaseError("GitHub 返回了意外的数据结构")
    return data


async def latest_release() -> Release | None:
    """The newest published release, or None when there is no version yet."""
    data = await _release_json(f"{api_base()}/repos/{repo_slug()}/releases/latest")
    release = parse_release(data)
    if release is None:
        tag = _text(data, "tag_name")
        if normalize_version(tag):
            raise ReleaseError(
                f"最新 Release {tag} 没有可安装的更新包，请维护者补传产物后重试"
            )
    return release


async def release_for(version: str) -> Release:
    """The release published for one exact version."""
    data = await _release_json(
        f"{api_base()}/repos/{repo_slug()}/releases/tags/v{version}"
    )
    release = parse_release(data)
    if release is None:
        raise ReleaseError(f"没有找到版本 {version} 的发布产物")
    return release


def _version_key(version: str) -> tuple[int, ...]:
    """A sortable key for a version string.

    Missing trailing zeros are dropped so ``1.0`` and ``1.0.0`` are the same
    release. A segment that is not a number sorts as zero instead of raising,
    because a locally built development version must never break the update
    flow.
    """
    parts: list[int] = []
    for part in version.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def version_gt(left: str, right: str) -> bool:
    """True when ``left`` is a newer version than ``right``."""
    return _version_key(left) > _version_key(right)


def version_eq(left: str, right: str) -> bool:
    """True when both versions describe the same release."""
    return _version_key(left) == _version_key(right)


async def download(release: Release) -> bytes:
    """Download the wheel and verify its digest when one is published."""
    try:
        async with httpx.AsyncClient(
            timeout=DOWNLOAD_TIMEOUT, **_client_kwargs()
        ) as client:
            response = await client.get(release.asset_url)
            response.raise_for_status()
            archive = response.content
    except httpx.HTTPError as error:
        raise ReleaseError(f"下载更新包失败：{type(error).__name__}") from None
    if not archive:
        raise ReleaseError("下载到的更新包是空的")
    if len(archive) > MAX_ASSET_BYTES:
        raise ReleaseError("更新包体积异常，已拒绝安装")
    if release.sha256:
        digest = hashlib.sha256(archive).hexdigest()
        if digest != release.sha256:
            raise ReleaseError("更新包校验失败（sha256 不匹配），已拒绝安装")
    return archive


def extract_wheel(archive: bytes, destination: Path) -> None:
    """Unpack a wheel into an empty directory.

    A wheel is a zip archive. Entries that escape the destination, symlinks
    and oversized archives are rejected instead of being written.
    """
    try:
        bundle = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile:
        raise ReleaseError("下载到的不是有效的更新包") from None
    with bundle:
        members = bundle.infolist()
        if not members:
            raise ReleaseError("更新包里没有文件")
        if len(members) > MAX_ARCHIVE_FILES:
            raise ReleaseError("更新包内文件过多，已拒绝安装")
        if sum(member.file_size for member in members) > MAX_ASSET_BYTES:
            raise ReleaseError("更新包解压后体积过大，已拒绝安装")
        root = destination.resolve()
        for member in members:
            if member.is_dir():
                continue
            parts = [
                part
                for part in PurePosixPath(member.filename).parts
                if part not in ("", ".")
            ]
            if not parts or ".." in parts or member.filename.startswith("/"):
                raise ReleaseError("更新包内路径不安全")
            mode = member.external_attr >> 16
            if mode and mode & 0o170000 == 0o120000:
                raise ReleaseError("更新包内含有不允许的链接")
            target = root.joinpath(*parts)
            if not str(target).startswith(f"{root}{os.sep}"):
                raise ReleaseError("更新包内路径不安全")
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)


def metadata_version(destination: Path) -> str | None:
    """The version the unpacked wheel declares in its metadata."""
    for info in destination.glob("*.dist-info"):
        metadata = info / "METADATA"
        if not metadata.is_file():
            continue
        try:
            text = metadata.read_text("utf-8", errors="replace")
        except OSError:
            continue
        match = re.search(r"^Version:\s*(\S+)\s*$", text, re.MULTILINE)
        if match:
            return match.group(1)
    return None


def release_package(release: Path) -> str:
    """The platform package a release directory carries.

    Memora renamed the platform package, so a release published before the
    rename still carries the old one. The platform has to be able to start
    such a release again when an administrator rolls back to it.
    """
    for package in (PACKAGE, LEGACY_PACKAGE):
        if (release / package / "__init__.py").is_file():
            return package
    raise ReleaseError("更新包内容不完整：缺少平台包")


def has_release_package(release: Path) -> bool:
    """Whether a release directory carries a platform package."""
    return any(
        (release / package / "__init__.py").is_file()
        for package in (PACKAGE, LEGACY_PACKAGE)
    )


def verify_release(destination: Path) -> None:
    """Confirm the unpacked directory really is a platform release."""
    release_package(destination)
    if not any(destination.glob("*.dist-info")):
        raise ReleaseError("更新包内容不完整：缺少版本信息")
    if metadata_version(destination) is None:
        raise ReleaseError("更新包内容不完整：缺少版本信息")


def releases_root(root: Path) -> Path:
    """The directory that holds every installed release."""
    return root / "releases"


def release_directory(root: Path, version: str) -> Path:
    """The directory of one installed release."""
    return releases_root(root) / version


def pointer_path(root: Path) -> Path:
    """The file that records the release the platform should run."""
    return releases_root(root) / "current.json"


def read_pointer(root: Path) -> Pointer | None:
    """The recorded release, or None when nothing was ever installed."""
    path = pointer_path(root)
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("version")
    location = data.get("path")
    if not isinstance(version, str) or not isinstance(location, str):
        return None
    return Pointer(
        version=version,
        path=location,
        updated_at=data.get("updated_at")
        if isinstance(data.get("updated_at"), str)
        else "",
    )


def write_pointer(root: Path, version: str) -> None:
    """Record the release the platform should run, atomically."""
    directory = releases_root(root)
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "version": version,
            "path": str(release_directory(root, version)),
            "updated_at": datetime.now(UTC).isoformat(),
        },
        ensure_ascii=False,
    )
    path = pointer_path(root)
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        temporary.write_text(payload, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def installed_versions(root: Path) -> list[str]:
    """Every installed release, newest first."""
    directory = releases_root(root)
    if not directory.is_dir():
        return []
    versions = [
        item.name
        for item in directory.iterdir()
        if item.is_dir() and normalize_version(item.name)
    ]
    return sorted(versions, key=_version_key, reverse=True)


def release_environment(release: Path) -> dict[str, str]:
    """The environment a release runs with.

    The release directory comes first on the import path so the new code wins
    over the copy installed in the image. ``MEMORA_RELEASE_BOOT`` stops the
    started process from activating a release again.
    """
    env = dict(os.environ)
    paths = [str(release)]
    existing = env.get("PYTHONPATH")
    if existing:
        paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    environment.export(env, "RELEASE_BOOT", "1")
    return env


def _windows_command(
    arguments: list[str], delay: float, module: str = f"{PACKAGE}.cli"
) -> list[str]:
    """A command that starts the platform after the old process released the port."""
    code = (
        "import json,runpy,sys,time;"
        f"time.sleep({delay!r});"
        "sys.argv=['memora']+json.loads(sys.argv[1]);"
        f"runpy.run_module({module!r},run_name='__main__')"
    )
    return [sys.executable, "-c", code, json.dumps(arguments)]


def exec_release(release: Path, arguments: list[str] | None = None) -> None:
    """Replace the running process with a release. This call does not return.

    On Linux ``execve`` swaps the process image, which keeps the process id
    and therefore keeps a container alive. Windows has no such call: the
    replacement is started as a child and the current process exits, so the
    child waits for the listening port to be released first.
    """
    module = f"{release_package(release)}.cli"
    argv = [sys.executable, "-m", module, *(arguments or [])]
    env = release_environment(release)
    if os.name == "nt":
        subprocess.Popen(
            _windows_command(arguments or [], WINDOWS_START_DELAY, module),
            env=env,
            cwd=os.getcwd(),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        os._exit(0)
    os.execve(argv[0], argv, env)


def exec_current() -> None:
    """Replace the running process with the very same installation."""
    argv = [sys.executable, "-m", "memora.cli"]
    if os.name == "nt":
        subprocess.Popen(
            _windows_command([], WINDOWS_START_DELAY),
            env=dict(os.environ),
            cwd=os.getcwd(),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        os._exit(0)
    os.execve(argv[0], argv, dict(os.environ))


def schedule_restart(release: Path, *, delay_seconds: float = RESTART_DELAY) -> None:
    """Restart into a release after the current response has been sent."""

    def _restart() -> None:
        time.sleep(delay_seconds)
        try:
            exec_release(release)
        except OSError:
            logger.exception("平台原地重启失败，服务继续运行当前版本")

    threading.Thread(target=_restart, daemon=True).start()


def schedule_restart_current(*, delay_seconds: float = RESTART_DELAY) -> None:
    """Restart the current installation after the response has been sent."""

    def _restart() -> None:
        time.sleep(delay_seconds)
        try:
            exec_current()
        except OSError:
            logger.exception("平台原地重启失败，服务继续运行当前版本")

    threading.Thread(target=_restart, daemon=True).start()


async def _drain(stream: asyncio.StreamReader | None, limit: int) -> bytes:
    """Read a child process stream, keeping at most ``limit`` bytes.

    The stream is drained to the end so the child never blocks on a full
    pipe, but only the first ``limit`` bytes are kept.
    """
    if stream is None:
        return b""
    kept: list[bytes] = []
    size = 0
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        if size < limit:
            kept.append(chunk[: limit - size])
            size += len(chunk)
    return b"".join(kept)


async def _terminate(process: asyncio.subprocess.Process) -> None:
    """Stop a child process that ran out of time."""
    try:
        process.kill()
        await asyncio.wait_for(process.wait(), timeout=10)
    except (OSError, TimeoutError):
        logger.warning("Could not stop the child process of the upgrade")


async def verify_import(release: Path, version: str) -> None:
    """Import the release in a separate interpreter and check where it came from.

    The version is read from the wheel metadata, not from ``__version__``: the
    release directory is not pip-installed, so the metadata lookup inside it
    would still report the version of the installation the server was started
    from. The imported module must come from the release directory itself,
    which is what proves the new code wins on the import path.
    """
    declared = metadata_version(release)
    if declared is None or not version_eq(declared, version):
        raise ReleaseError("新版本号与发布信息不一致，已放弃安装")
    code = f"import {release_package(release)} as platform; print(platform.__file__)"
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            code,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=release_environment(release),
            cwd=str(release),
        )
    except OSError:
        raise ReleaseError("新版本无法启动校验") from None
    try:
        stdout = await asyncio.wait_for(
            _drain(process.stdout, MAX_OUTPUT_BYTES), timeout=120
        )
        await asyncio.wait_for(process.wait(), timeout=30)
    except TimeoutError:
        await _terminate(process)
        raise ReleaseError("新版本启动校验超时，已放弃安装") from None
    if process.returncode:
        raise ReleaseError("新版本无法导入，已放弃安装")
    imported = stdout.decode("utf-8", errors="replace").strip()
    try:
        location, expected = await asyncio.gather(
            asyncio.to_thread(Path(imported).resolve),
            asyncio.to_thread(release.resolve),
        )
    except OSError:
        raise ReleaseError("新版本无法导入，已放弃安装") from None
    if location.parent.parent != expected:
        raise ReleaseError("新版本无法导入，已放弃安装")


async def upgrade_database(release: Path, root: Path) -> None:
    """Apply pending schema migrations with the code of the new release."""
    env = release_environment(release)
    environment.export(env, "DATA_DIR", str(root))
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            f"{release_package(release)}.cli",
            "db",
            "upgrade",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            cwd=str(release),
        )
    except OSError:
        raise ReleaseError("数据库升级未完成，已放弃安装") from None
    try:
        await asyncio.wait_for(_drain(process.stdout, MAX_OUTPUT_BYTES), timeout=600)
        await asyncio.wait_for(process.wait(), timeout=30)
    except TimeoutError:
        await _terminate(process)
        raise ReleaseError("数据库升级超时，已放弃安装") from None
    if process.returncode:
        raise ReleaseError("数据库升级失败，已放弃安装")
