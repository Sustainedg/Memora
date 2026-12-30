"""One platform-wide installation/switch job, owned by the single-server lifespan."""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora import manager
from memora.application import engine_recovery, engine_switch
from memora.infrastructure import environment
from memora.infrastructure.runtime.environments import (
    RuntimeSelectionInvalid,
    database_configuration_parseable,
    discard_first_install_proof,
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
    recovery_required: bool | None = None
    previous_pointer_present: bool | None = None
    initial_pointer_present: bool | None = None
    initial_pointer_sha256: str | None = None
    publish_pointer_sha256: str | None = None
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


class InstallationTargetLocked(ValueError):
    """A caller tried to target a version other than the platform pin."""


class InstallationStateInvalid(RuntimeError):
    """The durable installation snapshot exists but cannot be read safely."""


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
        self._last_written: Installation | None = None
        self._lock = asyncio.Lock()
        self._cancel_requested_job_id: str | None = None
        self._snapshot_state: Literal["absent", "ok", "unreadable"] = "absent"
        self._startup_retry_id: str | None = None
        self._unresolved_state = False

    def job_snapshot(self) -> Installation | None:
        """Keep live progress visible, but never advertise an uncommitted result."""
        job = self.current
        saved = self._last_written
        if (
            job is not None
            and job.status != "running"
            and self._task is not None
            and not self._task.done()
            and saved is not None
            and saved.id == job.id
        ):
            return saved.model_copy(deep=True)
        return job.model_copy(deep=True) if job is not None else None

    def _write(self, job: Installation) -> None:
        tmp = self._path.with_suffix(".tmp")
        try:
            tmp.write_text(job.model_dump_json(), encoding="utf-8")
            tmp.replace(self._path)
        finally:
            tmp.unlink(missing_ok=True)

    async def recover(self) -> None:
        """Load the durable job; never replay an interrupted install or switch."""
        self._snapshot_state = "absent"
        self._startup_retry_id = None
        self._unresolved_state = False
        try:
            self.current = Installation.model_validate_json(
                await asyncio.to_thread(self._path.read_bytes)
            )
        except FileNotFoundError:
            self.current = None
            return
        except (ValidationError, OSError):
            self.current = None
            self._snapshot_state = "unreadable"
            logger.warning("Installation snapshot could not be read")
            return
        self._snapshot_state = "ok"
        original_status = self.current.status
        if original_status == "running":
            job = self.current
            job.interrupted_stage = job.stage
            job.failed_stage = job.failed_stage or job.stage
            job.status = "interrupted"
            job.finished_at = datetime.now(UTC)
            job.stage = "interrupted"
            point = await asyncio.to_thread(
                engine_recovery.load_recovery_point, self.root, job.id
            )
            point_to_discard: engine_recovery.RecoveryPoint | None = None

            def restore_guard() -> None:
                if not engine_recovery.pointer_matches_task(
                    self.root,
                    candidate_environment_id=job.candidate_environment_id,
                    candidate_version=job.candidate_version,
                    expected_sha256=job.publish_pointer_sha256,
                ):
                    raise engine_recovery.RecoveryRestoreFailed("recovery_conflict")

            def block_missing_point() -> None:
                logger.error("引擎切换中断后恢复点不可用，保留现场并阻断 %s", job.id)
                job.status = "maintenance_blocked"
                job.stage = "maintenance_blocked"
                job.recovery.status = "failed"
                job.recovery.guidance = engine_switch.RECOVERY_POINT_GUIDANCE
                job.maintenance = True
                manager.enter_switch_maintenance()

            if point is not None:
                attribution = await asyncio.to_thread(
                    engine_recovery.pointer_attribution,
                    point,
                    candidate_environment_id=job.candidate_environment_id,
                    candidate_version=job.candidate_version,
                    expected_sha256=job.publish_pointer_sha256,
                )
                if attribution == "foreign" or (
                    attribution == "unchanged" and job.pointer_switched
                ):
                    logger.error("引擎切换中断后发现无法确认归属的指针变化 %s", job.id)
                    job.status = "maintenance_blocked"
                    job.stage = "maintenance_blocked"
                    job.recovery.status = "blocked"
                    job.recovery.guidance = engine_switch.RECOVERY_CONFLICT_GUIDANCE
                    job.maintenance = True
                    manager.enter_switch_maintenance()
                elif attribution == "candidate":
                    try:
                        storages = await engine_recovery.deployment_storages(
                            self.root, self._session_factory
                        )
                        storages_by_key = engine_switch._storage_map(storages)
                        with manager.switch_operator():
                            await engine_recovery.restore_recovery_point(
                                point,
                                storages_by_key=storages_by_key,
                                session_factory=self._session_factory,
                                guard=restore_guard,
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
                        point_to_discard = point
                    except Exception as error:  # noqa: BLE001 - safety boundary
                        conflict = getattr(error, "code", None) == "recovery_conflict"
                        logger.error(
                            "引擎切换中断后无法自动恢复 %s（%s）",
                            job.id,
                            type(error).__name__,
                        )
                        job.status = "maintenance_blocked"
                        job.stage = "maintenance_blocked"
                        job.recovery.status = "blocked" if conflict else "failed"
                        job.recovery.guidance = (
                            engine_switch.RECOVERY_CONFLICT_GUIDANCE
                            if conflict
                            else engine_switch.RECOVERY_GUIDANCE
                        )
                        job.maintenance = True
                        manager.enter_switch_maintenance()
                else:
                    job.recovery.status = "not_required"
                    job.recovery.guidance = (
                        "任务在切换引擎指针前中断，原引擎保持有效；未自动重试。"
                    )
                    job.maintenance = False
                    point_to_discard = point
            else:
                fresh_verified = (
                    job.recovery_required is False
                    and job.previous_pointer_present is False
                    and job.previous_version is None
                )
                pre_publish_stage = job.interrupted_stage in {
                    "queued",
                    "candidate_install",
                    "capability_verification",
                }
                pre_switch_proven = (
                    pre_publish_stage
                    and job.initial_pointer_present is not None
                    and not job.pointer_switched
                    and not job.maintenance
                    and job.publish_pointer_sha256 is None
                    and job.recovery_required is None
                    and job.recovery.status == "not_required"
                )
                upgrade_signs = bool(
                    job.pointer_switched
                    or job.maintenance
                    or job.previous_version is not None
                    or job.recovery_required is True
                    or job.previous_pointer_present is True
                    or job.publish_pointer_sha256 is not None
                    or job.interrupted_stage
                    in {
                        "backup_verification",
                        "stop_old_process",
                        "switch",
                        "business_verification",
                    }
                )
                if fresh_verified:
                    try:
                        present, _ = await asyncio.to_thread(
                            engine_switch._pointer_snapshot, self.root
                        )
                    except Exception:  # noqa: BLE001 - unreadable pointer
                        present = True
                    matches_candidate = (
                        await asyncio.to_thread(
                            engine_recovery.pointer_matches_task,
                            self.root,
                            candidate_environment_id=job.candidate_environment_id,
                            candidate_version=job.candidate_version,
                            expected_sha256=job.publish_pointer_sha256,
                        )
                        if job.publish_pointer_sha256 is not None
                        else False
                    )
                    if matches_candidate:
                        try:
                            await asyncio.to_thread(
                                engine_switch._restore_pointer_snapshot,
                                self.root,
                                False,
                                None,
                            )
                            job.pointer_switched = False
                            job.recovery.status = "restored"
                            job.recovery.guidance = (
                                "平台重启时发现本任务已写入候选引擎指针但状态未落盘，"
                                "已撤回候选指针并恢复原运行环境；未自动重试，请联系部署维护人员。"
                            )
                            job.maintenance = False
                        except Exception as error:  # noqa: BLE001 - safety boundary
                            logger.error(
                                "候选指针回退失败 %s（%s）",
                                job.id,
                                type(error).__name__,
                            )
                            job.status = "maintenance_blocked"
                            job.stage = "maintenance_blocked"
                            job.recovery.status = "failed"
                            job.recovery.guidance = engine_switch.RECOVERY_GUIDANCE
                            job.maintenance = True
                            manager.enter_switch_maintenance()
                    elif not present and not job.pointer_switched:
                        job.recovery.status = "not_required"
                        job.recovery.guidance = (
                            "任务在发布候选引擎指针前中断，原运行环境保持有效；"
                            "未自动重试，请联系部署维护人员。"
                        )
                        job.maintenance = False
                    else:
                        logger.error(
                            "引擎切换中断后发现无法确认归属的指针变化 %s", job.id
                        )
                        job.status = "maintenance_blocked"
                        job.stage = "maintenance_blocked"
                        job.recovery.status = "blocked"
                        job.recovery.guidance = engine_switch.RECOVERY_CONFLICT_GUIDANCE
                        job.maintenance = True
                        manager.enter_switch_maintenance()
                elif pre_switch_proven:
                    try:
                        present, payload = await asyncio.to_thread(
                            engine_switch._pointer_snapshot, self.root
                        )
                        current_sha = (
                            hashlib.sha256(payload).hexdigest()
                            if present and payload is not None
                            else None
                        )
                        pointer_unchanged = (
                            present == job.initial_pointer_present
                            and current_sha == job.initial_pointer_sha256
                        )
                    except Exception:  # noqa: BLE001 - unreadable pointer
                        pointer_unchanged = False
                    if pointer_unchanged:
                        job.maintenance = False
                        job.recovery.status = "not_required"
                        job.recovery.guidance = (
                            "任务在进入备份与切换窗口前中断，原运行环境未改变；"
                            "未自动重试，请联系部署维护人员。"
                        )
                    else:
                        logger.error(
                            "引擎切换中断后发现无法确认归属的指针变化 %s", job.id
                        )
                        job.status = "maintenance_blocked"
                        job.stage = "maintenance_blocked"
                        job.recovery.status = "blocked"
                        job.recovery.guidance = engine_switch.RECOVERY_CONFLICT_GUIDANCE
                        job.maintenance = True
                        manager.enter_switch_maintenance()
                elif upgrade_signs or not pre_publish_stage:
                    block_missing_point()
                else:
                    job.maintenance = False
                    job.recovery.status = "not_required"
                    job.recovery.guidance = (
                        "任务未进入切换窗口即中断；未自动重试，请联系部署维护人员。"
                    )

            # Persist the recovery outcome BEFORE discarding the recovery point,
            # removing the candidate environment, or releasing maintenance.
            try:
                persisted = await self._finish(job)
            except OSError:
                persisted = False
            if not persisted:
                job.maintenance = True
                manager.enter_switch_maintenance()
                self._unresolved_state = True
            elif not job.maintenance:
                if point_to_discard is not None:
                    try:
                        await engine_recovery.discard_recovery_point_async(
                            point_to_discard
                        )
                    except Exception as cleanup_error:  # noqa: BLE001
                        logger.warning(
                            "恢复终态落盘后无法清理恢复点 %s（%s）",
                            job.id,
                            type(cleanup_error).__name__,
                        )
                cleaned = True
                if job.candidate_environment_id:
                    cleaned = await self._discard_recorded_candidate(
                        job.candidate_environment_id
                    )
                    if cleaned:
                        job.candidate_environment_id = None
                        try:
                            persisted = await self._finish(job)
                        except OSError:
                            persisted = False
                manager.leave_switch_maintenance()
                if not persisted or not cleaned:
                    self._unresolved_state = True
        elif self.current.status == "maintenance_blocked" or self.current.maintenance:
            manager.enter_switch_maintenance()
        else:
            manager.leave_switch_maintenance()
            if original_status in {"succeeded", "rolled_back"}:
                point = await asyncio.to_thread(
                    engine_recovery.load_recovery_point,
                    self.root,
                    self.current.id,
                )
                if point is not None:
                    try:
                        await engine_recovery.discard_recovery_point_async(point)
                    except Exception as cleanup_error:  # noqa: BLE001
                        logger.warning(
                            "启动时清理历史恢复点失败 %s（%s）",
                            self.current.id,
                            type(cleanup_error).__name__,
                        )
        if original_status in {"failed", "rolled_back", "interrupted"}:
            self._startup_retry_id = self.current.id
            if (
                self.current.candidate_environment_id is not None
                or self.current.maintenance
                or self.current.pointer_switched
            ):
                self._unresolved_state = True
            if (
                original_status == "interrupted"
                and (
                    self.current.pointer_switched
                    or self.current.publish_pointer_sha256 is not None
                    or self.current.maintenance
                )
                and self.current.recovery.status not in {"restored", "not_required"}
            ):
                manager.enter_switch_maintenance()
                self._unresolved_state = True

    async def _discard_recorded_candidate(self, environment_id: str) -> bool:
        try:
            current = await asyncio.to_thread(
                engine_switch.active_environment, self.root
            )
            if current.environment_id == environment_id:
                logger.warning("候选环境仍是活动环境，保留未决记录")
                return False
            await asyncio.to_thread(
                engine_switch.environments.remove_environment,
                self.root,
                environment_id,
            )
            return True
        except (OSError, ValueError, RuntimeSelectionInvalid):
            logger.warning("无法清理中断任务记录的候选环境")
            return False

    async def start(
        self,
        action: Literal["install", "upgrade"],
        target: str | None,
        idempotency_key: str | None = None,
    ) -> Installation:
        pinned = pinned_engine_version()
        if target is not None and target != pinned:
            raise InstallationTargetLocked(target)
        target = pinned
        async with self._lock:
            if self._snapshot_state == "unreadable":
                raise InstallationStateInvalid()
            if self._unresolved_state or self._has_unresolved_residue(self.current):
                raise InstallationStateInvalid()
            if (
                self.current is not None
                and idempotency_key
                and self.current.idempotency_key == idempotency_key
            ):
                if self.current.action == action and self.current.target == target:
                    visible = self.job_snapshot()
                    assert visible is not None
                    return visible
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
                self._last_written = job.model_copy(deep=True)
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
            if task.cancelled() and job.status == "running":
                # The task was cancelled before its coroutine ever started, so
                # the CancelledError handler inside ``_run`` never executed.
                await self._finalize_user_cancel(job)
            return job.model_copy(deep=True)

    def _retry_allowed(self, retry_id: str | None) -> bool:
        """Whether a deployment retry ID may start a fresh job for the pin."""
        if retry_id is None or self.current is None:
            return False
        try:
            canonical = str(UUID(retry_id))
        except (ValueError, TypeError, AttributeError):
            logger.warning("启动重试参数格式无效，已忽略")
            return False
        if canonical != retry_id:
            logger.warning("启动重试参数格式无效，已忽略")
            return False
        if retry_id != self._startup_retry_id:
            logger.warning("启动重试参数不是本次启动读到的可重试终态任务，已忽略")
            return False
        job = self.current
        if job.id != canonical:
            logger.warning("启动重试参数与最近任务不匹配，已忽略")
            return False
        if job.status not in {"failed", "rolled_back", "interrupted"}:
            logger.warning("最近任务状态不满足部署重试条件，已忽略重试参数")
            return False
        if (
            job.maintenance
            or job.pointer_switched
            or job.candidate_environment_id is not None
            or job.recovery.status not in {"not_required", "restored"}
        ):
            logger.warning("最近任务存在未决恢复状态，已忽略重试参数")
            return False
        return True

    async def ensure_pinned_engine(self) -> Installation | None:
        """Start at most one background sync for the pinned engine at startup.

        Normal restarts never replay interrupted, failed, rolled-back or
        maintenance blocked jobs. Only the explicit deployment parameter
        ``MEMORA_ENGINE_RETRY_JOB_ID`` may authorize one fresh job for the
        latest eligible terminal snapshot (ADR-0018); corrupt snapshots,
        pointers and recovery blocks always fail closed.
        """
        pinned = pinned_engine_version()
        raw_retry = environment.get("ENGINE_RETRY_JOB_ID")
        retry_id = raw_retry.strip() if raw_retry else None
        if not retry_id:
            retry_id = None
        if self._snapshot_state == "unreadable":
            logger.warning("启动同步跳过：安装任务状态文件损坏或无法读取")
            return None
        if self._unresolved_state:
            logger.warning("启动同步跳过：上次恢复或终态写入未完成")
            return None
        current_job = self.current
        if (current_job is not None and current_job.status == "running") or (
            self._task is not None and not self._task.done()
        ):
            logger.warning("启动同步跳过：已有运行中的引擎任务")
            return None
        if manager.switch_maintenance_active() or (
            current_job is not None
            and (current_job.maintenance or current_job.status == "maintenance_blocked")
        ):
            logger.warning("启动同步跳过：引擎维护或恢复阻断中")
            return None
        if not should_auto_sync_engine():
            return None
        try:
            status = await asyncio.to_thread(environment_status, self.root)
        except (OSError, ValueError):
            logger.warning("启动同步跳过：无法读取活动引擎状态")
            return None
        if status.get("version_incompatible"):
            logger.warning("启动同步跳过：引擎版本高于平台锁定版本，不自动降级")
            return None
        status_name = status.get("status")
        if status_name in {"invalid_pointer", "invalid_environment"}:
            logger.warning("启动同步跳过：活动引擎指针或环境无效")
            return None
        current_version = status.get("version")
        if current_version is not None:
            try:
                current_parsed = Version(str(current_version))
                pinned_parsed = Version(pinned)
            except InvalidVersion:
                logger.warning("启动同步跳过：无法识别当前引擎版本")
                return None
            if current_parsed > pinned_parsed:
                logger.warning("启动同步跳过：活动引擎版本高于平台锁定版本")
                return None
            if current_parsed == pinned_parsed:
                # The pinned environment is already active without going
                # through a switch (for example the matching bundled engine).
                # A leftover provisioning journal must not authorize a future
                # first install once the bundled engine disappears.
                try:
                    await asyncio.to_thread(discard_first_install_proof, self.root)
                except (OSError, ValueError):
                    logger.warning("无法清理已过期的首次安装证明")
                return None
        retry_allowed = retry_id is not None and self._retry_allowed(retry_id)
        if current_job is not None and not retry_allowed:
            if current_job.status == "interrupted":
                return None
            if current_job.target in {pinned, None} and current_job.status in {
                "failed",
                "rolled_back",
            }:
                return None
        try:
            storages = await engine_recovery.deployment_storages(
                self.root, self._session_factory
            )
        except (engine_recovery.RecoveryUnavailable, OSError, ValueError):
            logger.warning("启动同步跳过：无法读取部署存储列表")
            return None
        if not await asyncio.to_thread(
            database_configuration_parseable, self.root, storages
        ):
            logger.warning("启动同步跳过：引擎数据库地址配置无法解析")
            return None
        needs_recovery = await asyncio.to_thread(
            engine_switch.switch_requires_recovery_point,
            self.root,
            storages,
            None,
        )
        action: Literal["install", "upgrade"] = (
            "upgrade" if current_version or needs_recovery else "install"
        )
        if retry_allowed:
            key = f"deploy-retry:{retry_id}:{uuid4().hex}"
        else:
            key = f"auto-sync:{pinned}:{uuid4().hex}"
        return await self.start(action, pinned, key)

    async def _finalize_user_cancel(self, job: Installation) -> None:
        job.status = "failed"
        job.error = "cancelled"
        job.failed_stage = job.stage
        job.finished_at = datetime.now(UTC)
        job.maintenance = False
        manager.leave_switch_maintenance()
        if (
            job.candidate_environment_id
            and not job.pointer_switched
            and await self._discard_recorded_candidate(job.candidate_environment_id)
        ):
            job.candidate_environment_id = None
        self._cancel_requested_job_id = None
        await self._finish(job)

    async def _finish(self, job: Installation) -> bool:
        snapshot = job.model_copy(deep=True)
        writer = asyncio.create_task(asyncio.to_thread(self._write, snapshot))
        cancelled = False
        try:
            while not writer.done():
                try:
                    await asyncio.shield(writer)
                except asyncio.CancelledError:
                    cancelled = True
            writer.result()
        except OSError:
            self._unresolved_state = True
            logger.warning("Could not persist installation %s", job.id)
            written = False
        else:
            self._last_written = snapshot
            if self._has_unresolved_residue(snapshot):
                self._unresolved_state = True
            written = True
        # Propagate cancellation of progress writes only after the file is idle.
        # A terminal write must return its outcome to persist_terminal().
        if cancelled and snapshot.status == "running":
            raise asyncio.CancelledError
        return written

    @staticmethod
    def _in_switch_window(job: Installation) -> bool:
        """Whether the job may have started backup, stop, publish, or verify."""
        return bool(
            job.pointer_switched
            or job.publish_pointer_sha256 is not None
            or job.maintenance
            or job.stage
            in {
                "backup_verification",
                "stop_old_process",
                "switch",
                "business_verification",
            }
        )

    @staticmethod
    def _has_unresolved_residue(job: Installation | None) -> bool:
        """A terminal job that still owns a candidate or switched pointer."""
        if job is None or job.status not in {
            "failed",
            "rolled_back",
            "interrupted",
        }:
            return False
        return bool(job.candidate_environment_id is not None or job.pointer_switched)

    async def _close_switch_window(self, job: Installation) -> None:
        """Let restart recover only after a managed shutdown confirmed API exit."""
        manager.enter_switch_maintenance()
        if (
            job.stage in {"stop_old_process", "switch", "business_verification"}
            or job.pointer_switched
        ):
            stopper = asyncio.create_task(manager.stop_workspace_apis())
            try:
                while not stopper.done():
                    try:
                        await asyncio.shield(stopper)
                    except asyncio.CancelledError:
                        # The original task cancellation is propagated by _run.
                        continue
                stopper.result()
            except (Exception, asyncio.CancelledError) as error:  # noqa: BLE001 - shutdown boundary
                logger.warning(
                    "Switch shutdown cannot confirm API exit (%s)", type(error).__name__
                )
                job.interrupted_stage = job.stage
                job.failed_stage = job.failed_stage or job.stage
                job.status = "maintenance_blocked"
                job.stage = "maintenance_blocked"
                job.finished_at = datetime.now(UTC)
                job.maintenance = True
                job.recovery.status = "blocked"
                job.recovery.guidance = (
                    "服务关停时无法确认引擎进程已退出。请保留现场并核实进程和数据状态。"
                )
                if not await self._finish(job) and not await self._finish(job):
                    logger.error("Could not persist shutdown block for %s", job.id)
                return

        # Keep the running snapshot, exact pointer evidence and recovery point.
        if job.recovery_required is not False:
            job.maintenance = True
        await self._finish(job)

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

        async def persist() -> bool:
            return await self._finish(job)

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
            if job.status != "running":
                # A terminal state (succeeded/rolled_back/maintenance_blocked/
                # failed) was already committed; never rewrite it on shutdown.
                return
            if job.id == self._cancel_requested_job_id:
                await self._finalize_user_cancel(job)
                return
            if self._in_switch_window(job):
                await self._close_switch_window(job)
                raise
            job.status = "interrupted"
            job.interrupted_stage = job.stage
            job.failed_stage = job.failed_stage or job.stage
            job.stage = "interrupted"
            job.maintenance = False
            manager.leave_switch_maintenance()
            if (
                job.candidate_environment_id
                and not job.pointer_switched
                and await self._discard_recorded_candidate(job.candidate_environment_id)
            ):
                job.candidate_environment_id = None
            job.finished_at = datetime.now(UTC)
            await self._finish(job)
            raise
        except InstallError as error:
            if job.status != "running":
                return
            job.status = "failed"
            job.error = str(error)
            job.failed_stage = job.stage
            job.finished_at = datetime.now(UTC)
            job.maintenance = False
            manager.leave_switch_maintenance()
            await self._finish(job)
        except TimeoutError:
            if job.status != "running":
                return
            job.status = "failed"
            job.error = "timeout"
            job.failed_stage = job.stage
            job.finished_at = datetime.now(UTC)
            job.maintenance = False
            manager.leave_switch_maintenance()
            await self._finish(job)
        except Exception as error:  # noqa: BLE001 - last boundary for detached task failures
            if job.status != "running":
                return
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
            if job.status == "running" and self._in_switch_window(job):
                manager.enter_switch_maintenance()
            elif job.status in {"succeeded", "rolled_back", "maintenance_blocked"}:
                if job.status != "maintenance_blocked" and not job.maintenance:
                    manager.leave_switch_maintenance()
            else:
                job.finished_at = job.finished_at or datetime.now(UTC)
                if not job.maintenance:
                    manager.leave_switch_maintenance()
                await self._finish(job)

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._cancel_requested_job_id = None
            job = self.current
            # Do not interrupt a rollback which may be writing files in a thread.
            rolling_back = (
                job is not None
                and job.status == "running"
                and job.failed_stage is not None
                and self._in_switch_window(job)
            )
            if not rolling_back:
                self._task.cancel()
            await asyncio.shield(asyncio.gather(self._task, return_exceptions=True))
