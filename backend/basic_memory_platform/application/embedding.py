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
            await process.wait()
            raise
        except asyncio.TimeoutError as error:
            process.kill()
            await process.wait()
            raise EmbeddingCheckFailed from error
        if (
            process.returncode
            or not stdout
            or len(stdout) > _MAX_WORKER_OUTPUT
        ):
            raise EmbeddingCheckFailed
