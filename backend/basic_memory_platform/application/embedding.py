"""Embedding provider checks against the isolated Basic Memory runtime."""

import asyncio
import json
from pathlib import Path

from basic_memory_platform.manager import runtime_python, workspace_environment

_MAX_WORKER_OUTPUT = 65_536
_WORKER = Path(__file__).resolve().parents[1] / "worker.py"


class EmbeddingRuntimeUnavailable(Exception):
    """The separately managed Basic Memory runtime is not installed."""


class EmbeddingCheckFailed(Exception):
    """The Basic Memory worker rejected the configured embedding provider."""


class DimensionMismatch(EmbeddingCheckFailed):
    pass


class EmbeddingService:
    """Run provider checks in the configured workspace environment."""

    def __init__(self, data_root: Path) -> None:
        self._data_root = data_root

    async def check(self, home: Path, settings: dict[str, object]) -> None:
        python = runtime_python(self._data_root)
        if not await asyncio.to_thread(python.exists):
            raise EmbeddingRuntimeUnavailable
        process = await asyncio.create_subprocess_exec(
            str(python),
            str(_WORKER),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=workspace_environment(home),
        )
        request = settings | {"action": "test"}
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(json.dumps(request).encode()), timeout=120
            )
        except asyncio.CancelledError:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
            raise
        except TimeoutError as error:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
            raise TimeoutError from error
        if process.returncode == 42:
            raise DimensionMismatch
        if process.returncode or not stdout or len(stdout) > _MAX_WORKER_OUTPUT:
            raise EmbeddingCheckFailed

    async def rebuild(self, home: Path, project: str, full: bool) -> None:
        process = await asyncio.create_subprocess_exec(
            str(runtime_python(self._data_root)),
            str(_WORKER),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=workspace_environment(home),
        )
        try:
            payload = {"action": "index", "project": project, "full": full}
            await asyncio.wait_for(
                process.communicate(json.dumps(payload).encode()), timeout=3600
            )
        finally:
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)
        if process.returncode:
            raise EmbeddingCheckFailed
