"""Platform self-upgrade: detect, install, roll back and restart in place.

The control plane is published as a wheel that carries the built frontend, so
one file is a complete new version of the platform. The service downloads
that wheel, verifies it, unpacks it into the data directory, applies the
pending schema migrations with the new code, moves the pointer to the new
release and finally restarts the process in place.

The restart replaces the running process image, so the process keeps its
identity: a container stays alive and a service manager keeps watching the
same process.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from memora import __version__, manager
from memora.infrastructure.runtime import releases
from memora.infrastructure.runtime.releases import ReleaseError

logger = logging.getLogger(__name__)

#: How many releases are kept on disk so a rollback stays possible.
KEEP_RELEASES = 3


class Stage(BaseModel):
    at: datetime
    message: str


class UpdateJob(BaseModel):
    """One platform upgrade or rollback."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    action: Literal["install", "rollback"]
    target: str | None = None
    status: Literal["running", "succeeded", "failed", "interrupted"] = "running"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    version: str | None = None
    error: str | None = None
    stages: list[Stage] = Field(default_factory=list)


class UpdateBusy(Exception):
    """Another upgrade job is still running."""


class UpdateService:
    """Keeps the running platform aligned with the installed releases."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._path = root / "update.json"
        self._task: asyncio.Task[None] | None = None
        self.current: UpdateJob | None = None
        self._lock = asyncio.Lock()

    def _write(self, job: UpdateJob) -> None:
        temporary = self._path.with_suffix(".tmp")
        try:
            temporary.write_text(job.model_dump_json(), encoding="utf-8")
            temporary.replace(self._path)
        finally:
            temporary.unlink(missing_ok=True)

    async def recover(self) -> None:
        """Load the last job and mark an interrupted one as such."""
        try:
            self.current = UpdateJob.model_validate_json(
                await asyncio.to_thread(self._path.read_bytes)
            )
        except FileNotFoundError:
            return
        except (ValidationError, OSError):
            logger.warning("Update snapshot could not be read")
            return
        if self.current.status == "running":
            self.current.status = "interrupted"
            self.current.finished_at = datetime.now(UTC)
            await self._finish(self.current)

    async def _finish(self, job: UpdateJob) -> None:
        try:
            await asyncio.to_thread(self._write, job)
        except OSError:
            logger.warning("Could not persist terminal state for update %s", job.id)

    async def overview(self) -> dict[str, object]:
        """The state the administrator sees on the upgrade page."""
        pointer, installed = await asyncio.gather(
            asyncio.to_thread(releases.read_pointer, self.root),
            asyncio.to_thread(releases.installed_versions, self.root),
        )
        return {
            "version": __version__,
            "pointer": pointer.version if pointer else None,
            "pointer_updated_at": pointer.updated_at if pointer else None,
            "installed": installed,
            "pending_restart": bool(
                pointer and not releases.version_eq(pointer.version, __version__)
            ),
            "job": self.current.model_dump(mode="json") if self.current else None,
        }

    async def check(self) -> dict[str, object]:
        """Ask the release repository for the newest published version."""
        release = await releases.latest_release()
        latest = release.version if release else None
        installed = await asyncio.to_thread(releases.installed_versions, self.root)
        return {
            "current": __version__,
            "latest": latest,
            "update_available": bool(
                latest and releases.version_gt(latest, __version__)
            ),
            "release": release.summary() if release else None,
            "installed": installed,
        }

    async def install(self, version: str | None = None) -> UpdateJob:
        """Install a release and restart the platform onto it."""
        async with self._lock:
            if self._task and not self._task.done():
                raise UpdateBusy
            if not manager.claim_platform_update():
                raise UpdateBusy
            job = UpdateJob(action="install", target=version)
            try:
                await asyncio.to_thread(self._write, job)
                self.current = job
                self._task = asyncio.create_task(self._run(job), name="memora-update")
            except BaseException:
                manager.release_platform_update()
                raise
            return job.model_copy(deep=True)

    async def rollback(self, version: str) -> UpdateJob:
        """Switch back to a release that is still installed."""
        async with self._lock:
            if self._task and not self._task.done():
                raise UpdateBusy
            if not manager.claim_platform_update():
                raise UpdateBusy
            job = UpdateJob(action="rollback", target=version)
            try:
                await asyncio.to_thread(self._write, job)
                self.current = job
                self._task = asyncio.create_task(self._run(job), name="memora-update")
            except BaseException:
                manager.release_platform_update()
                raise
            return job.model_copy(deep=True)

    async def restart(self) -> None:
        """Restart the platform onto the release the pointer records."""
        pointer = await asyncio.to_thread(releases.read_pointer, self.root)
        if pointer and await asyncio.to_thread(Path(pointer.path).is_dir):
            releases.schedule_restart(Path(pointer.path))
        else:
            releases.schedule_restart_current()

    async def _run(self, job: UpdateJob) -> None:
        def stage(message: str) -> None:
            job.stages = [
                *job.stages[-11:],
                Stage(at=datetime.now(UTC), message=message),
            ]

        try:
            if job.action == "install":
                await self._install(job, stage)
            else:
                await self._rollback(job, stage)
            job.status = "succeeded"
        except asyncio.CancelledError:
            job.status = "interrupted"
            raise
        except ReleaseError as error:
            job.status = "failed"
            job.error = str(error)
        except Exception as error:  # noqa: BLE001 - last boundary for detached tasks
            logger.error("Platform update %s failed (%s)", job.id, type(error).__name__)
            job.status = "failed"
            job.error = "升级过程出现意外错误，请查看平台日志。"
        finally:
            job.finished_at = datetime.now(UTC)
            await self._finish(job)
            manager.release_platform_update()

    async def _install(self, job: UpdateJob, stage: Callable[[str], None]) -> None:
        if job.target:
            release = await releases.release_for(job.target)
        else:
            release = await releases.latest_release()
            if release is None:
                raise ReleaseError("没有可安装的版本。")
        job.target = release.version
        stage(f"正在下载 {release.version}")
        archive = await releases.download(release)
        stage("正在校验更新包")
        destination = releases.release_directory(self.root, release.version)
        await asyncio.to_thread(self._replace_directory, destination)
        await asyncio.to_thread(releases.extract_wheel, archive, destination)
        await asyncio.to_thread(releases.verify_release, destination)
        stage("正在验证新版本")
        await releases.verify_import(destination, release.version)
        stage("正在升级数据库结构")
        await releases.upgrade_database(destination, self.root)
        stage("正在切换到新版本")
        await asyncio.to_thread(releases.write_pointer, self.root, release.version)
        job.version = release.version
        await asyncio.to_thread(self._prune, release.version)
        stage("升级完成，正在重启平台")
        releases.schedule_restart(destination)

    async def _rollback(self, job: UpdateJob, stage: Callable[[str], None]) -> None:
        version = job.target
        if not version:
            raise ReleaseError("请选择要回滚的版本。")
        directory = releases.release_directory(self.root, version)
        if not await asyncio.to_thread(releases.has_release_package, directory):
            raise ReleaseError("该版本未安装在服务器上，无法回滚。")
        stage(f"正在切换到 {version}")
        await asyncio.to_thread(releases.write_pointer, self.root, version)
        job.version = version
        stage("回滚完成，正在重启平台")
        releases.schedule_restart(directory)

    @staticmethod
    def _replace_directory(directory: Path) -> None:
        """Start from an empty directory so a failed install leaves nothing."""
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)

    def _prune(self, keep: str) -> None:
        """Drop old releases, but never the one that is about to run."""
        versions = releases.installed_versions(self.root)
        for version in versions[KEEP_RELEASES:]:
            if version in (keep, __version__):
                continue
            shutil.rmtree(
                releases.release_directory(self.root, version), ignore_errors=True
            )

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
