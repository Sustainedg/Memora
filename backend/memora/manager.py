"""Install and upgrade upstream Basic Memory outside the platform environment."""

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol

import httpx
from sqlalchemy.engine import make_url

from memora.infrastructure.deployment import data_root as resolve_data_root
from memora.infrastructure.deployment import load_config
from memora.infrastructure.project_storage import prepare_engine_paths
from memora.infrastructure.runtime.packages import (
    InstallError,
    Progress,
    install_package,
    releases,
    runtime_python,
)


class RuntimeStorage(Protocol):
    config_dir: Path
    basic_memory_dir: Path
    engine_start_dir: Path
    log_file: Path
    logs_dir: Path
    placeholder_dir: Path
    runtime_dir: Path
    data_root: Path


_api_processes: dict[Path, asyncio.subprocess.Process] = {}
_ports: dict[Path, int] = {}
_api_locks: dict[Path, asyncio.Lock] = {}
_install_lock = asyncio.Lock()
_maintenance: set[Path] = set()
_index_users: set[Path] = set()
_install_requested = False

#: Republishes the authorized project map before any engine process starts.
_publisher: Callable[[RuntimeStorage], Awaitable[bool]] | None = None


def set_publisher(
    publisher: Callable[[RuntimeStorage], Awaitable[bool]] | None,
) -> None:
    """Install the publication step that runs before every engine start."""
    global _publisher
    _publisher = publisher


def claim_install() -> bool:
    global _install_requested
    if _install_requested or _index_users or _maintenance:
        return False
    _install_requested = True
    return True


def release_install() -> None:
    global _install_requested
    _install_requested = False


def index_claimed(home: Path) -> bool:
    return home in _index_users or home in _maintenance


def claim_index(home: Path) -> bool:
    if _install_requested or home in _index_users or home in _maintenance:
        return False
    _index_users.add(home)
    return True


def release_index(home: Path) -> None:
    _index_users.discard(home)


async def terminate_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 10)
    except TimeoutError:
        pass
    finally:
        if process.returncode is None:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)


def runtime_active(home: Path) -> bool:
    key = getattr(home, "engine_start_dir", home)
    process = _api_processes.get(key)
    return process is not None and process.returncode is None


def running_runtime_url(home: Path) -> str | None:
    """Return the endpoint of a live engine without starting a new process."""
    key = getattr(home, "engine_start_dir", home)
    process = _api_processes.get(key)
    port = _ports.get(key)
    if process is None or process.returncode is not None or port is None:
        return None
    return f"http://127.0.0.1:{port}"


@asynccontextmanager
async def index_maintenance(home: Path) -> AsyncIterator[None]:
    """Keep a single workspace offline while the CLI owns its index.

    ``home`` is either a storage object or the already resolved engine start
    directory. Every engine entry point keys its state by ``engine_start_dir``,
    so this lock must use the same key or the exclusion silently stops working.
    """
    key = getattr(home, "engine_start_dir", home)
    async with _api_locks.setdefault(key, asyncio.Lock()):
        if _install_lock.locked() or key in _maintenance:
            raise RuntimeError("Runtime busy")
        _maintenance.add(key)
        try:
            process = _api_processes.pop(key, None)
            _ports.pop(key, None)
            if process and process.returncode is None:
                await terminate_process(process)
            yield
        finally:
            _maintenance.discard(key)


def _postgres_url() -> str | None:
    config = load_config(resolve_data_root())
    if config and make_url(config.database_url).drivername in {
        "postgresql",
        "postgresql+asyncpg",
    }:
        return config.database_url
    return None


POSTGRES_ADMIN_URL = _postgres_url()


def workspace_database_settings(workspace_id: str) -> dict[str, str]:
    """Resolve one centrally managed Basic Memory database for a workspace."""
    if POSTGRES_ADMIN_URL is None:
        return {"database_backend": "sqlite"}
    parsed = make_url(POSTGRES_ADMIN_URL)
    if parsed.drivername not in {"postgresql", "postgresql+asyncpg"}:
        raise RuntimeError("MEMORA_DATABASE_URL must be a PostgreSQL async URL")
    database = f"basic_memory_{workspace_id.replace('-', '')}"
    return {
        "database_backend": "postgres",
        "database_url": parsed.set(
            database=database, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False),
        "database_name": database,
    }


async def provision_workspace_database(workspace_id: str) -> dict[str, str]:
    """Create the centrally selected PostgreSQL database when Postgres is configured."""
    settings = workspace_database_settings(workspace_id)
    if POSTGRES_ADMIN_URL is None:
        return settings
    import asyncpg

    parsed = make_url(POSTGRES_ADMIN_URL).set(drivername="postgresql")
    connection = await asyncpg.connect(parsed.render_as_string(hide_password=False))
    try:
        exists = await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = $1)",
            settings["database_name"],
        )
        if not exists:
            await connection.execute(f'CREATE DATABASE "{settings["database_name"]}"')
    finally:
        await connection.close()
    return settings


def workspace_environment(storage: RuntimeStorage) -> dict[str, str]:
    """Build an isolated Basic Memory environment without host per-user overrides."""
    environment = os.environ.copy()
    for key in tuple(environment):
        if key.startswith(("BASIC_MEMORY_", "MEMORA_", "BMP_")) or key in {
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "FASTEMBED_CACHE_PATH",
        }:
            environment.pop(key)
    environment["BASIC_MEMORY_CONFIG_DIR"] = str(storage.basic_memory_dir)
    environment["BASIC_MEMORY_HOME"] = str(storage.placeholder_dir)
    return environment


async def install_or_upgrade(
    data_root: Path, *, version: str | None, progress: Progress
) -> str:
    progress("checking", "")
    options = await releases()
    if not options:
        raise InstallError("index_offline")
    if version and version not in options:
        raise InstallError("invalid_version")
    target = version or options[0]
    async with _install_lock:
        if _maintenance or _index_users:
            raise InstallError("index_busy")
        progress("stopping", "")
        await stop_workspace_apis()
        return await install_package(data_root, target, progress)


def _installing() -> dict[str, object]:
    return {"running": False, "installing": True, "reason": "Installation in progress"}


async def ensure_api_server(
    storage: RuntimeStorage, data_root: Path
) -> dict[str, object]:
    """Start this workspace's private Basic Memory HTTP API on loopback."""
    key = storage.engine_start_dir
    if key in _maintenance:
        return {"running": False, "reason": "Index maintenance"}
    if _install_lock.locked():
        return _installing()
    async with _api_locks.setdefault(key, asyncio.Lock()):
        return await _ensure_api_server(storage, data_root)


async def _ensure_api_server(
    storage: RuntimeStorage, data_root: Path
) -> dict[str, object]:
    """Perform the start-or-check work while the workspace lock is held."""
    key = storage.engine_start_dir
    if _install_lock.locked():
        return _installing()
    python = runtime_python(data_root)
    if not python.exists():
        return {"running": False, "reason": "Basic Memory is not installed"}
    process = _api_processes.get(key)
    if process is None or process.returncode is not None or key not in _ports:
        async with _install_lock:
            # Every engine process is started here, so the authorized project
            # map is republished at the only point that can spawn one. A failed
            # publication refuses the start instead of scanning stale paths.
            publisher = _publisher
            if publisher is not None and not await publisher(storage):
                return {
                    "running": False,
                    "reason": "Project registry could not be published",
                }
            await asyncio.to_thread(prepare_engine_paths, storage)
            with storage.log_file.open("ab") as log:
                process = await asyncio.create_subprocess_exec(
                    str(python),
                    str(Path(__file__).with_name("runtime_server.py")),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=log,
                    env=workspace_environment(storage),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    start_new_session=os.name != "nt",
                )
            _api_processes[key] = process
        assert process.stdout
        try:
            _ports[key] = int(
                await asyncio.wait_for(process.stdout.readline(), timeout=15)
            )
        except (ValueError, TimeoutError, asyncio.CancelledError) as error:
            if process.returncode is None:
                process.kill()
            await asyncio.wait_for(process.wait(), 5)
            if isinstance(error, asyncio.CancelledError):
                raise
            return {"running": False, "reason": "Runtime failed to bind"}
    url = f"http://127.0.0.1:{_ports[key]}"
    async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
        for attempt in range(60):
            if process.returncode is not None:
                break
            if attempt:
                await asyncio.sleep(0.5)
            try:
                response = await client.get(f"{url}/openapi.json")
            except httpx.HTTPError:
                continue
            if (
                process.returncode is None
                and response.status_code == 200
                and response.json().get("info", {}).get("title") == "Basic Memory API"
            ):
                return {"running": True, "url": url}
    process = _api_processes.pop(key, None)
    _ports.pop(key, None)
    if process is not None and process.returncode is None:
        await terminate_process(process)
    return {
        "running": False,
        "reason": "Basic Memory API did not start; inspect its workspace log",
    }


async def restart_workspace(storage: RuntimeStorage, data_root: Path) -> bool:
    """Reload this workspace's configuration without stopping other tenants."""
    key = storage.engine_start_dir
    if _install_lock.locked() or key in _maintenance or key in _index_users:
        return False
    async with _api_locks.setdefault(key, asyncio.Lock()):
        process = _api_processes.pop(key, None)
        _ports.pop(key, None)
        if process and process.returncode is None:
            await terminate_process(process)
        runtime = await _ensure_api_server(storage, data_root)
        return bool(runtime.get("running"))


async def stop_workspace_apis() -> None:
    """Stop runtime processes started by this platform process."""
    processes = tuple(_api_processes.values())
    _api_processes.clear()
    _ports.clear()
    await asyncio.gather(
        *(terminate_process(process) for process in processes), return_exceptions=True
    )
