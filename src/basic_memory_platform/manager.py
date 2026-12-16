"""Install and upgrade upstream Basic Memory outside the platform environment."""

import asyncio
import os
import sys
from pathlib import Path
import httpx


def runtime_python(data_root: Path) -> Path:
    """Return the dedicated package environment's interpreter path."""
    environment = data_root / "basic-memory-runtime"
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


async def installation_status(data_root: Path) -> dict[str, object]:
    """Read the separately managed package version, if installed."""
    python = runtime_python(data_root)
    installed_version: str | None = None
    if python.exists():
        process = await asyncio.create_subprocess_exec(
            str(python), "-m", "pip", "show", "basic-memory",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await process.communicate()
        installed_version = next(
            (line.partition(":")[2].strip() for line in stdout.decode().splitlines() if line.startswith("Version:")),
            None,
        )
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get("https://pypi.org/pypi/basic-memory/json")
        response.raise_for_status()
        latest_version = response.json()["info"]["version"]
    return {
        "installed": installed_version is not None,
        "version": installed_version,
        "latest_version": latest_version,
        "update_available": installed_version is not None and installed_version != latest_version,
        "runtime": str(python),
    }


async def install_or_upgrade(data_root: Path, *, upgrade: bool) -> dict[str, str]:
    """Create an isolated environment and install the upstream PyPI release."""
    environment = data_root / "basic-memory-runtime"
    if not runtime_python(data_root).exists():
        create = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "venv", str(environment),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, error = await create.communicate()
        if create.returncode:
            raise RuntimeError(error.decode("utf-8", errors="replace"))
    command = [str(runtime_python(data_root)), "-m", "pip", "install"]
    if upgrade:
        command.append("--upgrade")
    command.append("basic-memory")
    process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, error = await process.communicate()
    if process.returncode:
        raise RuntimeError(error.decode("utf-8", errors="replace"))
    return {"status": "installed" if not upgrade else "upgraded"}
