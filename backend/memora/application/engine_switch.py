"""Controlled Basic Memory engine switch with a verified recovery point."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Protocol
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from memora import manager
from memora.application import engine_recovery
from memora.application.engine_preflight import (
    EnginePreflightService,
)
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    SharedEngineStorage,
    UserStorage,
)
from memora.infrastructure.runtime import environments, packages
from memora.infrastructure.runtime.environments import (
    RuntimeSelection,
    RuntimeSelectionInvalid,
    active_environment,
    environment_version,
)
from memora.infrastructure.runtime.packages import CandidateEnvironment, InstallError

logger = logging.getLogger(__name__)

SWITCH_STAGES = (
    "candidate_install",
    "capability_verification",
    "backup_verification",
    "stop_old_process",
    "switch",
    "business_verification",
)
TERMINAL_STAGES = ("completed", "rolled_back", "maintenance_blocked", "interrupted")
RECOVERY_GUIDANCE = (
    "切换失败且无法完整恢复原引擎状态，平台已进入维护阻断。"
    "请暂停同步和写入，不要删除引擎目录、数据库或恢复点；"
    "按最近的服务器备份恢复数据后重启平台，并在引擎管理页确认运行版本。"
)


class EngineSwitchError(RuntimeError):
    """A safe, actionable switch failure code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SwitchableJob(Protocol):
    id: str
    action: str
    target: str | None
    status: str
    stage: str
    failed_stage: str | None
    interrupted_stage: str | None
    version: str | None
    previous_version: str | None
    candidate_version: str | None
    candidate_environment_id: str | None
    compatibility_record_id: str | None
    pointer_switched: bool
    maintenance: bool
    recovery: object
    error: str | None


async def install_candidate_for_switch(
    root: Path, *, version: str, progress: packages.Progress
) -> CandidateEnvironment:
    """Install one candidate while the switch job already holds the lock."""
    return await manager.install_candidate_locked(
        root, version=version, progress=progress
    )


def _safe_code(error: BaseException) -> str:
    if isinstance(error, EngineSwitchError):
        return error.code
    if isinstance(error, engine_recovery.RecoveryUnavailable):
        return error.code
    if isinstance(error, engine_recovery.RecoveryRestoreFailed):
        return error.code
    if isinstance(error, InstallError):
        return str(error)
    if isinstance(error, RuntimeSelectionInvalid):
        return "runtime_selection_invalid"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, OSError):
        return "storage"
    return "internal"


def _selection_version(selection: RuntimeSelection) -> str | None:
    if selection.version:
        return selection.version
    if selection.python.is_file():
        return environment_version(selection.root)
    return None


def _validate_candidate(
    root: Path, candidate: CandidateEnvironment, expected_version: str
) -> None:
    try:
        canonical = str(UUID(candidate.environment_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise EngineSwitchError("candidate_invalid") from error
    if candidate.environment_id != canonical:
        raise EngineSwitchError("candidate_invalid")
    try:
        layout = RuntimeEnvironments.for_root(root)
        expected_root = layout.environment_root(canonical)
    except (ValueError, OSError) as error:
        raise EngineSwitchError("candidate_invalid") from error
    if candidate.root != expected_root:
        raise EngineSwitchError("candidate_invalid")
    if candidate.version != expected_version:
        raise EngineSwitchError("candidate_invalid")
    if not candidate.python.is_file():
        raise EngineSwitchError("candidate_invalid")
    if environment_version(candidate.root) != expected_version:
        raise EngineSwitchError("candidate_invalid")


async def _check_engine_registry(url: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.get(f"{url}/v2/projects/")
    except httpx.HTTPError as error:
        raise EngineSwitchError("business_verification_failed") from error
    if response.status_code != 200:
        raise EngineSwitchError("business_verification_failed")
    try:
        payload = response.json()
    except ValueError as error:
        raise EngineSwitchError("business_verification_failed") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("projects"), list):
        raise EngineSwitchError("business_verification_failed")


async def verify_business_runtime(
    root: Path,
    storages: list[UserStorage | SharedEngineStorage],
    *,
    environment_id: str,
    version: str,
) -> dict[str, object]:
    """Prove the activated candidate serves the real configurations and registry."""
    try:
        selection = await asyncio.to_thread(active_environment, root)
    except RuntimeSelectionInvalid as error:
        raise EngineSwitchError("business_verification_failed") from error
    if (
        selection.legacy
        or selection.environment_id != environment_id
        or selection.version != version
    ):
        raise EngineSwitchError("business_verification_failed")
    for storage in storages:
        runtime = await manager.ensure_api_server(storage, root)
        if not runtime.get("running"):
            raise EngineSwitchError("business_verification_failed")
        url = runtime.get("url")
        if not isinstance(url, str):
            raise EngineSwitchError("business_verification_failed")
        await _check_engine_registry(url)
    return {"engines": len(storages)}


async def verify_restored_runtime(
    root: Path,
    point: engine_recovery.RecoveryPoint,
    storages: list[UserStorage | SharedEngineStorage],
) -> dict[str, object]:
    """Confirm the restored pointer selects the old version and serves data again."""
    source = point.metadata.source
    try:
        selection = await asyncio.to_thread(active_environment, root)
    except RuntimeSelectionInvalid as error:
        raise engine_recovery.RecoveryRestoreFailed(
            "runtime_restore_invalid"
        ) from error
    version = await asyncio.to_thread(_selection_version, selection)
    if (
        selection.legacy != source.legacy
        or selection.environment_id != source.environment_id
        or version != source.version
        or (source.python_present and not selection.python.is_file())
    ):
        raise engine_recovery.RecoveryRestoreFailed("runtime_restore_invalid")
    engines = 0
    if source.python_present:
        for storage in storages:
            runtime = await manager.ensure_api_server(storage, root)
            if not runtime.get("running"):
                raise engine_recovery.RecoveryRestoreFailed(
                    "restored_engine_unavailable"
                )
            url = runtime.get("url")
            if not isinstance(url, str):
                raise engine_recovery.RecoveryRestoreFailed(
                    "restored_engine_unavailable"
                )
            try:
                await _check_engine_registry(url)
            except EngineSwitchError as error:
                raise engine_recovery.RecoveryRestoreFailed(
                    "restored_engine_unavailable"
                ) from error
            engines += 1
    return {"engines": engines}


def _storage_map(
    storages: list[UserStorage | SharedEngineStorage],
) -> dict[str, UserStorage | SharedEngineStorage]:
    result: dict[str, UserStorage | SharedEngineStorage] = {}
    for storage in storages:
        if isinstance(storage, SharedEngineStorage):
            result["shared"] = storage
        else:
            result[f"user:{storage.owner_id}"] = storage
    return result


async def _resolve_target(root: Path, job: SwitchableJob) -> str:
    del root
    if job.target:
        version = job.target
    else:
        options = await packages.releases()
        if not options:
            raise EngineSwitchError("index_offline")
        version = options[0]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or len(version) > 32:
        raise EngineSwitchError("invalid_version")
    return version


async def execute_switch(
    root: Path,
    job: SwitchableJob,
    *,
    progress: packages.Progress,
    on_stage,
    persist,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """Run candidate install, preflight, backup, switch, verify and rollback."""
    root = await asyncio.to_thread(lambda: Path(root).resolve())
    point: engine_recovery.RecoveryPoint | None = None
    candidate: CandidateEnvironment | None = None
    storages: list[UserStorage | SharedEngineStorage] = []
    storages_by_key: dict[str, UserStorage | SharedEngineStorage] = {}

    async def stage(name: str) -> None:
        job.stage = name
        on_stage(name)
        await persist()

    async def discard_candidate() -> None:
        nonlocal candidate
        if candidate is None:
            return
        try:
            layout = RuntimeEnvironments.for_root(root)
            layout.environment_root(candidate.environment_id)
            await asyncio.to_thread(
                environments.remove_environment, root, candidate.environment_id
            )
        except (OSError, ValueError):
            logger.warning("切换失败后无法清理候选环境")
        candidate = None
        job.candidate_environment_id = None

    try:
        await stage("candidate_install")
        try:
            source_selection = await asyncio.to_thread(active_environment, root)
        except RuntimeSelectionInvalid as error:
            raise EngineSwitchError("runtime_selection_invalid") from error
        job.previous_version = await asyncio.to_thread(
            _selection_version, source_selection
        )

        target = await _resolve_target(root, job)
        candidate = await install_candidate_for_switch(
            root, version=target, progress=progress
        )
        _validate_candidate(root, candidate, target)
        job.candidate_version = candidate.version
        job.candidate_environment_id = candidate.environment_id
        await persist()

        await stage("capability_verification")
        preflight = EnginePreflightService(root)
        record = await preflight.run_preflight(
            candidate, upgrade=job.action == "upgrade"
        )
        job.compatibility_record_id = record.id
        if not record.verified or (
            job.action == "upgrade" and not record.cross_version
        ):
            await preflight.discard_candidate(candidate)
            job.candidate_environment_id = None
            candidate = None
            raise EngineSwitchError(
                "preflight_unverified"
                if not record.verified
                else "cross_version_unverified"
            )
        await persist()

        storages = await engine_recovery.deployment_storages(root, session_factory)
        storages_by_key = _storage_map(storages)

        await stage("backup_verification")
        manager.enter_switch_maintenance()
        job.maintenance = True
        await persist()
        try:
            point = await engine_recovery.create_recovery_point(
                root,
                job_id=job.id,
                storages=storages,
                session_factory=session_factory,
            )
            await engine_recovery.verify_recovery_point(point)
        except engine_recovery.RecoveryUnavailable as error:
            manager.leave_switch_maintenance()
            job.maintenance = False
            job.recovery.status = "not_required"
            raise EngineSwitchError(
                error.code or "recovery_point_unavailable"
            ) from error
        job.recovery.status = "verified"
        job.recovery.evidence = {
            "storages": len(point.metadata.storages),
            "projects": sum(1 for item in point.metadata.projects if item.present),
            "mappings": len(point.metadata.mappings),
        }
        await persist()

        await stage("stop_old_process")
        await manager.stop_workspace_apis()

        await stage("switch")
        await engine_recovery.verify_recovery_point(point)
        if engine_recovery.pointer_differs_from_recovery(point):
            raise EngineSwitchError("runtime_changed")
        await asyncio.to_thread(
            environments.write_pointer,
            root,
            environments.new_pointer(candidate.environment_id, candidate.version),
        )
        job.pointer_switched = True
        await persist()

        await stage("business_verification")
        await verify_business_runtime(
            root,
            storages,
            environment_id=candidate.environment_id,
            version=candidate.version,
        )
        if point is not None:
            await engine_recovery.discard_recovery_point_async(point)
        job.status = "succeeded"
        job.version = candidate.version
        job.stage = "completed"
        job.recovery.status = "not_required"
        job.recovery.guidance = None
        job.maintenance = False
        manager.leave_switch_maintenance()
        on_stage("completed")
        await persist()
        return
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - terminal boundary of the switch task
        code = _safe_code(error)
        failed_stage = job.stage
        job.failed_stage = failed_stage
        job.error = code
        logger.warning(
            "引擎切换失败 %s 阶段 %s（%s）",
            job.id,
            failed_stage,
            code,
        )
        pointer_changed = bool(
            point is not None
            and (
                job.pointer_switched
                or engine_recovery.pointer_differs_from_recovery(point)
            )
        )
        if point is not None and pointer_changed:
            try:
                await manager.stop_workspace_apis()
                with manager.switch_operator():
                    restored = await engine_recovery.restore_recovery_point(
                        point,
                        storages_by_key=storages_by_key,
                        session_factory=session_factory,
                    )
                    verification = await verify_restored_runtime(root, point, storages)
                await discard_candidate()
                await engine_recovery.discard_recovery_point_async(point)
                job.status = "rolled_back"
                job.stage = "rolled_back"
                job.pointer_switched = False
                job.version = point.metadata.source.version
                job.recovery.status = "restored"
                job.recovery.guidance = "业务复验未通过，已自动恢复切换前的引擎版本、配置、数据库和项目文件。"
                job.recovery.evidence = {
                    "storages": int(restored.get("storages", 0)),
                    "projects": int(restored.get("projects", 0)),
                    "mappings": int(restored.get("mappings", 0)),
                    "restored_engines": int(verification.get("engines", 0)),
                }
                job.maintenance = False
                manager.leave_switch_maintenance()
                on_stage("rolled_back")
                await persist()
            except Exception as restore_error:  # noqa: BLE001 - maintenance boundary
                logger.error(
                    "引擎切换回滚失败 %s（%s）",
                    job.id,
                    getattr(restore_error, "code", type(restore_error).__name__),
                )
                job.status = "maintenance_blocked"
                job.stage = "maintenance_blocked"
                job.recovery.status = "failed"
                job.recovery.guidance = RECOVERY_GUIDANCE
                job.maintenance = True
                manager.enter_switch_maintenance()
                on_stage("maintenance_blocked")
                await persist()
            return

        # The old pointer and data are untouched: release maintenance and
        # remove any candidate that was never activated.
        job.status = "failed"
        job.stage = failed_stage
        job.pointer_switched = False
        job.maintenance = False
        job.recovery.status = "not_required"
        manager.leave_switch_maintenance()
        await discard_candidate()
        if point is not None:
            await engine_recovery.discard_recovery_point_async(point)
        on_stage(failed_stage)
        await persist()
