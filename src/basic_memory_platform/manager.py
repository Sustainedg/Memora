"""Install and upgrade upstream Basic Memory outside the platform environment."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
from packaging.version import Version
from sqlalchemy.engine import make_url

_api_processes: dict[Path, asyncio.subprocess.Process] = {}
_api_locks: dict[Path, asyncio.Lock] = {}
_install_lock = asyncio.Lock()
SYSTEM_DATABASE_URL = os.getenv(
    "BMP_DATABASE_URL",
    f"sqlite+aiosqlite:///{(Path(os.getenv('BMP_DATA_DIR', './platform-data')).resolve() / 'platform.db').as_posix()}",
)
_configured_database_url = make_url(SYSTEM_DATABASE_URL)
POSTGRES_ADMIN_URL = (
    SYSTEM_DATABASE_URL
    if _configured_database_url.drivername in {"postgresql", "postgresql+asyncpg"}
    else None
)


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


def runtime_python(data_root: Path) -> Path:
    """Return the dedicated package environment's interpreter path."""
    environment = data_root / "basic-memory-runtime"
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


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


async def installed_version(data_root: Path) -> str | None:
    """Read the version from the separately managed package environment."""
    python = runtime_python(data_root)
    if not python.exists():
        return None
    process = await asyncio.create_subprocess_exec(
        str(python),
        "-m",
        "pip",
        "show",
        "basic-memory",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await process.communicate()
    if process.returncode:
        return None
    return next(
        (
            line.partition(":")[2].strip()
            for line in stdout.decode().splitlines()
            if line.startswith("Version:")
        ),
        None,
    )


async def installation_status(data_root: Path) -> dict[str, object]:
    """Compare the installed package against the current PyPI release."""
    python = runtime_python(data_root)
    current = await installed_version(data_root)
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get("https://pypi.org/pypi/basic-memory/json")
        response.raise_for_status()
        latest_version = response.json()["info"]["version"]
    return {
        "installed": current is not None,
        "version": current,
        "latest_version": latest_version,
        "update_available": current is not None
        and Version(latest_version) > Version(current),
        "runtime": str(python),
    }


async def install_or_upgrade(data_root: Path, *, upgrade: bool) -> dict[str, str]:
    """Create an isolated environment and install the upstream PyPI release."""
    async with _install_lock:
        if upgrade:
            await stop_workspace_apis()
        environment = data_root / "basic-memory-runtime"
        if not runtime_python(data_root).exists():
            create = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "venv",
                str(environment),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, error = await create.communicate()
            if create.returncode:
                raise RuntimeError(error.decode("utf-8", errors="replace"))
        command = [str(runtime_python(data_root)), "-m", "pip", "install"]
        if upgrade:
            command.append("--upgrade")
        command.append("basic-memory")
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        output, error = await process.communicate()
        if process.returncode:
            raise RuntimeError(error.decode("utf-8", errors="replace"))
        version = await installed_version(data_root)
        return {
            "status": "installed" if not upgrade else "upgraded",
            "version": version or "unknown",
            "detail": output.decode("utf-8", errors="replace")[-1200:],
        }


async def ensure_api_server(home: Path, data_root: Path) -> dict[str, object]:
    """Start this workspace's private Basic Memory HTTP API on loopback."""
    async with _install_lock:
        lock = _api_locks.setdefault(home, asyncio.Lock())
        async with lock:
            return await _ensure_api_server(home, data_root)


async def _ensure_api_server(home: Path, data_root: Path) -> dict[str, object]:
    """Perform the start-or-check work while the workspace lock is held."""
    python = runtime_python(data_root)
    if not python.exists():
        return {"running": False, "reason": "Basic Memory is not installed"}
    state = home / "api-runtime.json"
    if state.exists():
        port = int(json.loads(state.read_text("utf-8"))["port"])
    else:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        state.write_text(json.dumps({"port": port}), encoding="utf-8")
    url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(timeout=1) as client:
            response = await client.get(f"{url}/openapi.json")
            if (
                response.status_code == 200
                and response.json().get("info", {}).get("title") == "Basic Memory API"
            ):
                return {"running": True, "url": url}
    except httpx.HTTPError:
        pass
    environment = workspace_environment(home)
    log_path = home / "basic-memory-api.log"
    running = _api_processes.get(home)
    if running is None or running.returncode is not None:
        with log_path.open("ab") as log_file:
            _api_processes[home] = await asyncio.create_subprocess_exec(
                str(python),
                "-m",
                "uvicorn",
                "basic_memory.api.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                stdout=log_file,
                stderr=log_file,
                env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
    async with httpx.AsyncClient(timeout=1) as client:
        for _ in range(60):
            await asyncio.sleep(0.5)
            try:
                response = await client.get(f"{url}/openapi.json")
            except httpx.HTTPError:
                continue
            if (
                response.status_code == 200
                and response.json().get("info", {}).get("title") == "Basic Memory API"
            ):
                return {"running": True, "url": url}
    process = _api_processes.pop(home, None)
    if process is not None and process.returncode is None:
        process.terminate()
        await process.wait()
    return {
        "running": False,
        "reason": "Basic Memory API did not start; inspect its workspace log",
    }


async def stop_workspace_apis() -> None:
    """Stop runtime processes started by this platform process."""
    processes = tuple(_api_processes.values())
    _api_processes.clear()
    for process in processes:
        if process.returncode is None:
            process.terminate()
    await asyncio.gather(
        *(process.wait() for process in processes), return_exceptions=True
    )
