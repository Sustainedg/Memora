"""Install and upgrade upstream Basic Memory outside the platform environment."""

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from sqlalchemy.engine import make_url

from basic_memory_platform.infrastructure.deployment import load_config
from basic_memory_platform.infrastructure.runtime.packages import (
    InstallError,
    Progress,
    install_package,
    releases,
    runtime_python,
)

_api_processes: dict[Path, asyncio.subprocess.Process] = {}
_ports: dict[Path, int] = {}
_api_locks: dict[Path, asyncio.Lock] = {}
_install_lock = asyncio.Lock()
_maintenance: set[Path] = set()
_index_users: set[Path] = set()
_install_requested = False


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
    process = _api_processes.get(home)
    return process is not None and process.returncode is None


@asynccontextmanager
async def index_maintenance(home: Path) -> AsyncIterator[None]:
    """Keep a single workspace offline while the CLI owns its index."""
    async with _api_locks.setdefault(home, asyncio.Lock()):
        if _install_lock.locked() or home in _maintenance:
            raise RuntimeError("Runtime busy")
        _maintenance.add(home)
        try:
            process = _api_processes.pop(home, None)
            _ports.pop(home, None)
            if process and process.returncode is None:
                await terminate_process(process)
            yield
        finally:
            _maintenance.discard(home)


def _postgres_url() -> str | None:
    config = load_config(Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve())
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
        raise RuntimeError(
            "BMP_BASIC_MEMORY_DATABASE_URL must be a PostgreSQL async URL"
        )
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


def workspace_environment(home: Path) -> dict[str, str]:
    """Build an isolated Basic Memory environment without host per-user overrides."""
    environment = os.environ.copy()
    for key in tuple(environment):
        if key.startswith(("BASIC_MEMORY_", "BMP_")) or key in {
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "FASTEMBED_CACHE_PATH",
        }:
            environment.pop(key)
    environment["BASIC_MEMORY_CONFIG_DIR"] = str(home / "config")
    environment["BASIC_MEMORY_HOME"] = str(home / "notes")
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


async def ensure_api_server(home: Path, data_root: Path) -> dict[str, object]:
    """Start this workspace's private Basic Memory HTTP API on loopback."""
    if home in _maintenance:
        return {"running": False, "reason": "Index maintenance"}
    if _install_lock.locked():
        return _installing()
    async with _api_locks.setdefault(home, asyncio.Lock()):
        return await _ensure_api_server(home, data_root)


async def _ensure_api_server(home: Path, data_root: Path) -> dict[str, object]:
    """Perform the start-or-check work while the workspace lock is held."""
    if _install_lock.locked():
        return _installing()
    python = runtime_python(data_root)
    if not python.exists():
        return {"running": False, "reason": "Basic Memory is not installed"}
    process = _api_processes.get(home)
    if process is None or process.returncode is not None or home not in _ports:
        async with _install_lock:
            with (home / "basic-memory-api.log").open("ab") as log:
                process = await asyncio.create_subprocess_exec(
                    str(python),
                    str(Path(__file__).with_name("runtime_server.py")),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=log,
                    env=workspace_environment(home),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    start_new_session=os.name != "nt",
                )
            _api_processes[home] = process
        assert process.stdout
        try:
            _ports[home] = int(
                await asyncio.wait_for(process.stdout.readline(), timeout=15)
            )
        except (ValueError, TimeoutError, asyncio.CancelledError) as error:
            if process.returncode is None:
                process.kill()
            await asyncio.wait_for(process.wait(), 5)
            if isinstance(error, asyncio.CancelledError):
                raise
            return {"running": False, "reason": "Runtime failed to bind"}
    url = f"http://127.0.0.1:{_ports[home]}"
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
    process = _api_processes.pop(home, None)
    _ports.pop(home, None)
    if process is not None and process.returncode is None:
        await terminate_process(process)
    return {
        "running": False,
        "reason": "Basic Memory API did not start; inspect its workspace log",
    }


async def restart_workspace(home: Path, data_root: Path) -> bool:
    """Reload this workspace's configuration without stopping other tenants."""
    if _install_lock.locked() or home in _maintenance or home in _index_users:
        return False
    async with _api_locks.setdefault(home, asyncio.Lock()):
        process = _api_processes.pop(home, None)
        _ports.pop(home, None)
        if process and process.returncode is None:
            await terminate_process(process)
        runtime = await _ensure_api_server(home, data_root)
        return bool(runtime.get("running"))


async def stop_workspace_apis() -> None:
    """Stop runtime processes started by this platform process."""
    processes = tuple(_api_processes.values())
    _api_processes.clear()
    _ports.clear()
    await asyncio.gather(
        *(terminate_process(process) for process in processes), return_exceptions=True
    )
