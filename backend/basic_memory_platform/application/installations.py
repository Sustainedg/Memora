"""One platform-wide installation job, owned by the single-server lifespan."""

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from basic_memory_platform.infrastructure.runtime.packages import InstallError
from basic_memory_platform.manager import (
    claim_install,
    install_or_upgrade,
    release_install,
)

logger = logging.getLogger(__name__)


class Event(BaseModel):
    at: datetime
    stage: str
    package: str = ""
    completed: int = 0
    total: int = 0


class Installation(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    action: Literal["install", "upgrade"]
    target: str | None
    status: Literal["running", "succeeded", "failed", "interrupted"] = "running"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    version: str | None = None
    error: str | None = None
    events: list[Event] = Field(default_factory=list)
    event_count: int = 0


class InstallationBusy(Exception):
    pass


class InstallationService:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._path = root / "installation.json"
        self._task: asyncio.Task[None] | None = None
        self.current: Installation | None = None
        self._lock = asyncio.Lock()

    def _write(self, job: Installation) -> None:
        tmp = self._path.with_suffix(".tmp")
        try:
            tmp.write_text(job.model_dump_json(), encoding="utf-8")
            tmp.replace(self._path)
        finally:
            tmp.unlink(missing_ok=True)

    async def recover(self) -> None:
        try:
            self.current = Installation.model_validate_json(
                await asyncio.to_thread(self._path.read_bytes)
            )
        except FileNotFoundError:
            return
        except (ValidationError, OSError):
            logger.warning("Installation snapshot could not be read")
            return
        if self.current.status == "running":
            self.current.status = "interrupted"
            self.current.finished_at = datetime.now(UTC)
            await self._finish(self.current)

    async def start(
        self, action: Literal["install", "upgrade"], target: str | None
    ) -> Installation:
        async with self._lock:
            if self._task and not self._task.done():
                raise InstallationBusy
            job = Installation(action=action, target=target)
            if not claim_install():
                raise InstallationBusy
            try:
                await asyncio.to_thread(self._write, job)
                self.current = job
                self._task = asyncio.create_task(
                    self._run(job), name="basic-memory-installation"
                )
                self._task.add_done_callback(lambda _: release_install())
            finally:
                if self._task is None or self._task.done():
                    release_install()
            return job.model_copy(deep=True)

    async def _finish(self, job: Installation) -> None:
        try:
            await asyncio.to_thread(self._write, job)
        except OSError:
            logger.warning(
                "Could not persist terminal state for installation %s", job.id
            )

    async def _run(self, job: Installation) -> None:
        def progress(
            stage: str, package: str, completed: int = 0, total: int = 0
        ) -> None:
            event = Event(
                at=datetime.now(UTC),
                stage=stage,
                package=package,
                completed=completed,
                total=total,
            )
            job.events = [*job.events[-11:], event]
            job.event_count += 1

        try:
            job.version = await install_or_upgrade(
                self.root, version=job.target, progress=progress
            )
            job.status = "succeeded"
        except asyncio.CancelledError:
            job.status = "interrupted"
            raise
        except InstallError as error:
            job.status = "failed"
            job.error = str(error)
        except TimeoutError:
            job.status = "failed"
            job.error = "timeout"
        except Exception as error:  # noqa: BLE001 - last boundary for detached task failures
            logger.error("Installation %s failed (%s)", job.id, type(error).__name__)
            job.status = "failed"
            job.error = "internal"
        finally:
            job.finished_at = datetime.now(UTC)
            await self._finish(job)

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
