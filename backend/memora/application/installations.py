"""One platform-wide installation/switch job, owned by the single-server lifespan."""

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora import manager
from memora.application import engine_recovery, engine_switch
from memora.infrastructure import environment
from memora.infrastructure.runtime.environments import (
    environment_status,
    pinned_engine_version,
)
from memora.infrastructure.runtime.packages import InstallError

logger = logging.getLogger(__name__)

_AUTO_SYNC_DEFAULT = False


def set_auto_sync_default(enabled: bool) -> None:
    """Whether a real server start should synchronize the pinned engine."""
    global _AUTO_SYNC_DEFAULT
    _AUTO_SYNC_DEFAULT = bool(enabled)


def should_auto_sync_engine() -> bool:
    """Resolve the explicit environment override, then the server default."""
    raw = environment.get("AUTO_SYNC_ENGINE")
    if raw is not None and raw.strip():
        value = raw.strip().lower()
        if value in {"1", "true", "yes"}:
            return True
        if value in {"0", "false", "no"}:
            return False
    return _AUTO_SYNC_DEFAULT


class Event(BaseModel):
    at: datetime
    stage: str
    package: str = ""
    completed: int = 0
    total: int = 0


class RecoveryState(BaseModel):
    status: Literal["not_required", "verified", "restored", "failed", "blocked"] = (
        "not_required"
    )
    guidance: str | None = None
    evidence: dict[str, object] = Field(default_factory=dict)


class Installation(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    action: Literal["install", "upgrade"]
    target: str | None
    idempotency_key: str | None = None
    status: Literal[
        "running",
        "succeeded",
        "failed",
        "interrupted",
        "rolled_back",
        "maintenance_blocked",
    ] = "running"
    stage: str = "queued"
    failed_stage: str | None = None
    interrupted_stage: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    version: str | None = None
    previous_version: str | None = None
    candidate_version: str | None = None
    candidate_environment_id: str | None = None
    compatibility_record_id: str | None = None
    pointer_switched: bool = False
    maintenance: bool = False
    recovery: RecoveryState = Field(default_factory=RecoveryState)
    error: str | None = None
    events: list[Event] = Field(default_factory=list)
    event_count: int = 0


class InstallationBusy(Exception):
    pass


class InstallationNotCancellable(Exception):
    """The current job is absent or already past the cancelable window."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class InstallationService:
    def __init__(
        self,
        root: Path,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        run_preflight: bool = False,
    ) -> None:
        self.root = root
        self._session_factory = session_factory
        self._run_preflight = run_preflight
        self._path = root / "installation.json"
        self._task: asyncio.Task[None] | None = None
        self.current: Installation | None = None
        self._lock = asyncio.Lock()
        self._cancel_requested_job_id: str | None = None

    def _write(self, job: Installation) -> None:
        tmp = self._path.with_suffix(".tmp")
        try:
            tmp.write_text(job.model_dump_json(), encoding="utf-8")
            tmp.replace(self._path)
        finally:
            tmp.unlink(missing_ok=True)

    async def recover(self) -> None:
        """Load the durable job; never replay an interrupted install or switch."""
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
            job = self.current
            job.interrupted_stage = job.stage
            job.failed_stage = job.failed_stage or job.stage
            job.status = "interrupted"
            job.finished_at = datetime.now(UTC)
            job.stage = "interrupted"
            point = await asyncio.to_thread(
                engine_recovery.load_recovery_point, self.root, job.id
            )
            if point is not None:
                try:
                    if job.pointer_switched or await asyncio.to_thread(
                        engine_recovery.pointer_differs_from_recovery, point
                    ):
                        storages = await engine_recovery.deployment_storages(
                            self.root, self._session_factory
                        )
                        storages_by_key = engine_switch._storage_map(storages)
                        with manager.switch_operator():
                            await engine_recovery.restore_recovery_point(
                                point,
                                storages_by_key=storages_by_key,
                                session_factory=self._session_factory,
                            )
                            await engine_switch.verify_restored_runtime(
                                self.root, point, storages
                            )
                        job.pointer_switched = False
                        job.version = point.metadata.source.version
                        job.recovery.status = "restored"
                        job.recovery.guidance = (
                            "平台重启后已按恢复点恢复切换前的引擎版本和项目数据。"
                        )
                        job.recovery.evidence = {
                            "storages": len(point.metadata.storages),
                            "projects": sum(
                                1 for item in point.metadata.projects if item.present
                            ),
                            "mappings": len(point.metadata.mappings),
                        }
                        job.maintenance = False
                        manager.leave_switch_maintenance()
                    else:
                        job.recovery.status = "not_required"
                        job.recovery.guidance = (
                            "任务在切换引擎指针前中断，原引擎保持有效；未自动重试。"
                        )
                        job.maintenance = False
                        manager.leave_switch_maintenance()
                    await engine_recovery.discard_recovery_point_async(point)
                except Exception as error:  # noqa: BLE001 - safety boundary
                    logger.error(
                        "引擎切换中断后无法自动恢复 %s（%s）",
                        job.id,
                        type(error).__name__,
                    )
                    job.status = "maintenance_blocked"
                    job.stage = "maintenance_blocked"
                    job.recovery.status = "failed"
                    job.recovery.guidance = engine_switch.RECOVERY_GUIDANCE
                    job.maintenance = True
                    manager.enter_switch_maintenance()
            elif (
                job.pointer_switched
                or job.interrupted_stage in {"switch", "business_verification"}
                or job.maintenance
            ):
                job.status = "maintenance_blocked"
                job.stage = "maintenance_blocked"
                job.recovery.status = "failed"
                job.recovery.guidance = engine_switch.RECOVERY_GUIDANCE
                job.maintenance = True
                manager.enter_switch_maintenance()
            else:
                job.maintenance = False
                job.recovery.status = "not_required"
                job.recovery.guidance = (
                    "任务未进入切换窗口即中断；未自动重试，请重新提交。"
                )
                manager.leave_switch_maintenance()

            if not job.maintenance and job.candidate_environment_id:
                await self._discard_recorded_candidate(job.candidate_environment_id)
                job.candidate_environment_id = None
            await self._finish(job)
        elif self.current.status == "maintenance_blocked" or self.current.maintenance:
            manager.enter_switch_maintenance()
        else:
            manager.leave_switch_maintenance()

    async def _discard_recorded_candidate(self, environment_id: str) -> None:
        try:
            current = await asyncio.to_thread(
                engine_switch.active_environment, self.root
            )
            if current.environment_id == environment_id:
                return
            await asyncio.to_thread(
                engine_switch.environments.remove_environment,
                self.root,
                environment_id,
            )
        except (OSError, ValueError):
            logger.warning("无法清理中断任务记录的候选环境")

    async def start(
        self,
        action: Literal["install", "upgrade"],
        target: str | None,
        idempotency_key: str | None = None,
    ) -> Installation:
        async with self._lock:
            if (
                self.current is not None
                and idempotency_key
                and self.current.idempotency_key == idempotency_key
            ):
                if self.current.action == action and self.current.target == target:
                    return self.current.model_copy(deep=True)
                raise InstallationBusy
            if self.current is not None and (
                self.current.maintenance or self.current.status == "maintenance_blocked"
            ):
                raise InstallationBusy
            if manager.switch_maintenance_active():
                raise InstallationBusy
            if self._task and not self._task.done():
                raise InstallationBusy
            job = Installation(
                action=action,
                target=target,
                idempotency_key=idempotency_key,
            )
            if not manager.claim_install():
                raise InstallationBusy
            try:
                await asyncio.to_thread(self._write, job)
                self.current = job
                self._task = asyncio.create_task(
                    self._run(job), name="basic-memory-engine-switch"
                )
                self._task.add_done_callback(lambda _: manager.release_install())
            finally:
                if self._task is None or self._task.done():
                    manager.release_install()
            return job.model_copy(deep=True)

    async def cancel(self) -> Installation:
        """Cancel a running job only while it is still installing its candidate."""
        async with self._lock:
            job = self.current
            if (
                job is None
                or job.status != "running"
                or self._task is None
                or self._task.done()
            ):
                raise InstallationNotCancellable("no_running_job")
            if (
                job.stage not in {"queued", "candidate_install"}
                or job.maintenance
                or job.pointer_switched
            ):
                raise InstallationNotCancellable("not_cancellable_stage")
            self._cancel_requested_job_id = job.id
            task = self._task
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        current = self.current
        if current is None:
            raise InstallationNotCancellable("no_running_job")
        return current.model_copy(deep=True)

    async def ensure_pinned_engine(self) -> Installation | None:
        """Start one background sync when the active engine is behind the pin.

        Never replays interrupted, failed, rolled back or maintenance blocked
        jobs (ADR-0002), and never overrides a corrupt pointer.
        """
        if not should_auto_sync_engine():
            return None
        pinned = pinned_engine_version()
        status = await asyncio.to_thread(environment_status, self.root)
        if status.get("status") == "invalid_pointer":
            logger.warning("启动自动同步引擎跳过：活动引擎指针无效")
            return None
        current_version = status.get("version")
        if current_version == pinned:
            return None
        current_job = self.current
        if (
            (current_job is not None and current_job.status == "running")
            or (self._task is not None and not self._task.done())
            or manager.switch_maintenance_active()
            or (current_job is not None and current_job.maintenance)
            or (current_job is not None and current_job.status == "maintenance_blocked")
        ):
            return None
        if current_job is not None:
            if current_job.status == "interrupted":
                return None
            if current_job.target == pinned and current_job.status in {
                "failed",
                "rolled_back",
            }:
                return None
        action: Literal["install", "upgrade"] = (
            "upgrade" if current_version else "install"
        )
        return await self.start(action, pinned, f"auto-sync:{pinned}:{uuid4().hex}")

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

        def on_stage(stage: str) -> None:
            event = Event(at=datetime.now(UTC), stage=stage)
            job.events = [*job.events[-11:], event]
            job.event_count += 1

        async def persist() -> None:
            await self._finish(job)

        try:
            async with manager.install_execution():
                with manager.switch_operator():
                    options: dict[str, object] = {}
                    if self._run_preflight:
                        options["run_preflight"] = True
                    await engine_switch.execute_switch(
                        self.root,
                        job,
                        progress=progress,
                        on_stage=on_stage,
                        persist=persist,
                        session_factory=self._session_factory,
                        **options,
                    )
        except asyncio.CancelledError:
            if job.id == self._cancel_requested_job_id:
                job.status = "failed"
                job.error = "cancelled"
                job.failed_stage = job.stage
                job.finished_at = datetime.now(UTC)
                job.maintenance = False
                manager.leave_switch_maintenance()
                if job.candidate_environment_id and not job.pointer_switched:
                    await self._discard_recorded_candidate(job.candidate_environment_id)
                    job.candidate_environment_id = None
                self._cancel_requested_job_id = None
                await self._finish(job)
                return
            job.status = "interrupted"
            job.interrupted_stage = job.stage
            job.failed_stage = job.failed_stage or job.stage
            job.stage = "interrupted"
            if job.pointer_switched:
                job.maintenance = True
                manager.enter_switch_maintenance()
            else:
                job.maintenance = False
                manager.leave_switch_maintenance()
            if job.candidate_environment_id and not job.pointer_switched:
                await self._discard_recorded_candidate(job.candidate_environment_id)
                job.candidate_environment_id = None
            job.finished_at = datetime.now(UTC)
            await self._finish(job)
            raise
        except InstallError as error:
            job.status = "failed"
            job.error = str(error)
            job.failed_stage = job.stage
            job.finished_at = datetime.now(UTC)
            job.maintenance = False
            manager.leave_switch_maintenance()
            await self._finish(job)
        except TimeoutError:
            job.status = "failed"
            job.error = "timeout"
            job.failed_stage = job.stage
            job.finished_at = datetime.now(UTC)
            job.maintenance = False
            manager.leave_switch_maintenance()
            await self._finish(job)
        except Exception as error:  # noqa: BLE001 - last boundary for detached task failures
            logger.error("Installation %s failed (%s)", job.id, type(error).__name__)
            job.status = "failed"
            job.error = "internal"
            job.failed_stage = job.stage
            job.finished_at = datetime.now(UTC)
            job.maintenance = False
            manager.leave_switch_maintenance()
            await self._finish(job)
        finally:
            if self._cancel_requested_job_id == job.id:
                self._cancel_requested_job_id = None
            job.finished_at = job.finished_at or datetime.now(UTC)
            if job.status != "maintenance_blocked" and not job.maintenance:
                manager.leave_switch_maintenance()
            await self._finish(job)

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
