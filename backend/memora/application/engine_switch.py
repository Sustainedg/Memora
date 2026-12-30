"""Controlled Basic Memory engine switch with a verified recovery point."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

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
    bundled_environment,
    environment_version,
    new_bundled_pointer,
    pinned_engine_version,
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
    "按最近的服务器备份恢复数据后重启平台，并在平台概览页确认运行版本。"
)
RECOVERY_CONFLICT_GUIDANCE = (
    "切换或恢复期间检测到无法确认归属的引擎指针变化，已保留当前指针、恢复点和候选现场"
    "并进入维护阻断。请人工核对当前指针与恢复点，不要自动覆盖、删除或重放。"
)
RECOVERY_POINT_GUIDANCE = (
    "切换中断后无法加载或核验本次切换的恢复点，已保留当前指针、候选环境和残留恢复点"
    "并进入维护阻断。请人工核对数据与恢复点后再处理，不要自动重放或删除现场。"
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


def switch_requires_recovery_point(
    root: Path,
    storages: list[UserStorage | SharedEngineStorage],
    previous_version: str | None,
) -> bool:
    """Whether a switch needs a verified recovery point before touching state.

    Only a fresh deployment with no durable pointer, no local SQLite database
    and no prior runnable environment can skip the recovery point. PostgreSQL
    has no local database file, so an existing PostgreSQL deployment is only
    treated as fresh when the first-run provisioning proof is present and
    valid; otherwise it must take the recovery-point path (which safely
    refuses PostgreSQL snapshots).
    """
    if previous_version is not None:
        return True
    try:
        pointer = environments.read_pointer(root)
    except RuntimeSelectionInvalid:
        return True
    if pointer is not None:
        return True
    try:
        postgres = environments.deployment_uses_postgres(root)
        for storage in storages:
            if storage.database.exists():
                return True
            config_file = storage.config_file
            if not config_file.exists():
                continue
            try:
                payload = json.loads(config_file.read_text("utf-8"))
            except (OSError, ValueError):
                return True
            if not isinstance(payload, dict):
                return True
            if payload.get("database_backend") == "postgres":
                postgres = True
    except OSError:
        return True
    if not postgres:
        return False
    return not environments.first_install_proof(root)


_PROBE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMP",
    "TEMP",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


def _probe_environment() -> dict[str, str]:
    """Minimal compatible environment for the lightweight import probe."""
    env = {key: os.environ[key] for key in _PROBE_ENV_KEYS if key in os.environ}
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


async def _verify_import(python: Path) -> None:
    """Fast check that the selected interpreter really imports Basic Memory."""
    process = await asyncio.create_subprocess_exec(
        str(python),
        "-c",
        "import basic_memory",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=_probe_environment(),
    )
    try:
        async with asyncio.timeout(30):
            code = await process.wait()
    except TimeoutError as error:
        raise EngineSwitchError("preflight_unverified") from error
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await asyncio.gather(process.wait(), return_exceptions=True)
    if code != 0:
        raise EngineSwitchError("preflight_unverified")


def _pointer_snapshot(root: Path) -> tuple[bool, bytes | None]:
    pointer = RuntimeEnvironments.for_root(root).pointer_file
    if not pointer.exists() and not pointer.is_symlink():
        return False, None
    if pointer.is_symlink() or not pointer.is_file():
        raise EngineSwitchError("runtime_selection_invalid")
    return True, pointer.read_bytes()


def _restore_pointer_snapshot(root: Path, present: bool, payload: bytes | None) -> None:
    pointer = RuntimeEnvironments.for_root(root).pointer_file
    if not present:
        if pointer.exists():
            if pointer.is_symlink() or not pointer.is_file():
                raise EngineSwitchError("runtime_restore_invalid")
            pointer.unlink()
        return
    if (
        payload is None
        or pointer.exists()
        and (pointer.is_symlink() or not pointer.is_file())
    ):
        raise EngineSwitchError("runtime_restore_invalid")
    temporary = pointer.with_name(f"{pointer.name}.{uuid4().hex}.restore.tmp")
    try:
        temporary.write_bytes(payload)
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(pointer)
        if os.name != "nt":
            pointer.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)


async def _assert_no_downgrade(root: Path, target: str) -> None:
    try:
        exceeds = await asyncio.to_thread(
            environments.selection_exceeds_target, root, target
        )
    except RuntimeSelectionInvalid as error:
        raise EngineSwitchError("runtime_selection_invalid") from error
    if exceeds:
        raise EngineSwitchError("version_incompatible")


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
    environment_id: str | None,
    version: str,
    bundled: bool = False,
) -> dict[str, object]:
    """Prove the activated candidate serves the real configurations and registry."""
    try:
        selection = await asyncio.to_thread(active_environment, root)
    except RuntimeSelectionInvalid as error:
        raise EngineSwitchError("business_verification_failed") from error
    if selection.legacy or selection.version != version:
        raise EngineSwitchError("business_verification_failed")
    if bundled:
        if not selection.bundled:
            raise EngineSwitchError("business_verification_failed")
    elif selection.bundled or selection.environment_id != environment_id:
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
        or selection.bundled != source.bundled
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
    if await asyncio.to_thread(engine_recovery.pointer_differs_from_recovery, point):
        raise engine_recovery.RecoveryRestoreFailed("recovery_conflict")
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
    pinned = pinned_engine_version()
    version = job.target or pinned
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or len(version) > 32:
        raise EngineSwitchError("invalid_version")
    if version != pinned:
        raise EngineSwitchError("version_locked")
    return version


async def execute_switch(
    root: Path,
    job: SwitchableJob,
    *,
    progress: packages.Progress,
    on_stage,
    persist,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    run_preflight: bool = False,
) -> None:
    """Run candidate install, preflight, backup, switch, verify and rollback."""
    root = await asyncio.to_thread(lambda: Path(root).resolve())
    point: engine_recovery.RecoveryPoint | None = None
    candidate: CandidateEnvironment | None = None
    using_bundled = False
    target = ""
    initial_pointer: tuple[bool, bytes | None] = (False, None)
    publish_attempted = False
    storages: list[UserStorage | SharedEngineStorage] = []
    storages_by_key: dict[str, UserStorage | SharedEngineStorage] = {}

    async def stage(name: str) -> None:
        job.stage = name
        on_stage(name)
        await persist()

    async def persist_ok() -> bool:
        result = await persist()
        return result is not False

    async def persist_terminal() -> bool:
        if job.finished_at is None:
            job.finished_at = datetime.now(UTC)
        if await persist_ok():
            return True
        logger.warning("引擎切换终态落盘失败 %s，保留维护与可核验现场", job.id)
        job.status = "maintenance_blocked"
        job.stage = "maintenance_blocked"
        job.maintenance = True
        if job.recovery.status not in {"blocked", "failed"}:
            job.recovery.status = "blocked"
            job.recovery.guidance = RECOVERY_GUIDANCE
        manager.enter_switch_maintenance()
        await persist_ok()
        return False

    async def cleanup_after_commit(
        cleanup_point: engine_recovery.RecoveryPoint | None,
        *,
        discard_proof: bool = False,
    ) -> None:
        """Best-effort cleanup after a terminal status is already durable.

        A failure or shutdown cancellation here must never roll back or mutate
        the committed terminal state; leftover artifacts are cleaned on the
        next startup.
        """
        try:
            if cleanup_point is not None:
                await engine_recovery.discard_recovery_point_async(cleanup_point)
            if discard_proof:
                try:
                    await asyncio.to_thread(
                        environments.discard_first_install_proof, root
                    )
                except (OSError, ValueError):
                    logger.warning("首次安装成功后无法清理安装证明文件")
        except asyncio.CancelledError:
            logger.warning("终态落盘后清理被中断 %s，留待下次启动幂等清理", job.id)
        except Exception as cleanup_error:  # noqa: BLE001 - post-commit boundary
            logger.warning(
                "终态落盘后清理失败 %s（%s），保留已提交状态",
                job.id,
                type(cleanup_error).__name__,
            )
        finally:
            manager.leave_switch_maintenance()

    async def discard_candidate() -> bool:
        nonlocal candidate
        if candidate is None:
            return True
        try:
            layout = RuntimeEnvironments.for_root(root)
            layout.environment_root(candidate.environment_id)
            await asyncio.to_thread(
                environments.remove_environment, root, candidate.environment_id
            )
        except (OSError, ValueError):
            logger.warning("切换失败后无法清理候选环境")
            return False
        candidate = None
        job.candidate_environment_id = None
        return True

    try:
        await stage("candidate_install")
        initial_pointer = await asyncio.to_thread(_pointer_snapshot, root)
        job.initial_pointer_present = initial_pointer[0]
        job.initial_pointer_sha256 = (
            hashlib.sha256(initial_pointer[1]).hexdigest()
            if initial_pointer[0] and initial_pointer[1] is not None
            else None
        )
        try:
            source_selection = await asyncio.to_thread(active_environment, root)
        except RuntimeSelectionInvalid as error:
            raise EngineSwitchError("runtime_selection_invalid") from error
        job.previous_version = await asyncio.to_thread(
            _selection_version, source_selection
        )

        target = await _resolve_target(root, job)
        await _assert_no_downgrade(root, target)
        bundled = await asyncio.to_thread(bundled_environment, root)
        if bundled is not None and bundled.version == target:
            using_bundled = True
            candidate = None
            job.candidate_version = target
            job.candidate_environment_id = None
        else:
            candidate = await install_candidate_for_switch(
                root, version=target, progress=progress
            )
            _validate_candidate(root, candidate, target)
            job.candidate_version = candidate.version
            job.candidate_environment_id = candidate.environment_id
        await persist()

        await stage("capability_verification")
        if run_preflight and not using_bundled:
            assert candidate is not None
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
        else:
            python = (
                bundled.python
                if using_bundled and bundled is not None
                else candidate.python
                if candidate is not None
                else None
            )
            if python is None:
                raise EngineSwitchError("candidate_invalid")
            try:
                await _verify_import(python)
            except EngineSwitchError:
                await discard_candidate()
                raise

        storages = await engine_recovery.deployment_storages(root, session_factory)
        storages_by_key = _storage_map(storages)

        needs_recovery_point = await asyncio.to_thread(
            switch_requires_recovery_point,
            root,
            storages,
            job.previous_version,
        )
        if needs_recovery_point:
            await stage("backup_verification")
            manager.enter_switch_maintenance()
            job.maintenance = True
            if not await persist_ok():
                raise EngineSwitchError("storage")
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
            job.recovery_required = True
            job.previous_pointer_present = point.metadata.source.pointer_present
            if not await persist_ok():
                raise EngineSwitchError("storage")
        else:
            job.recovery_required = False
            job.previous_pointer_present = False
            job.recovery.status = "not_required"
            if not await persist_ok():
                raise EngineSwitchError("storage")

        await stage("stop_old_process")
        try:
            await manager.stop_workspace_apis()
        except Exception as stop_error:  # noqa: BLE001 - no tree confirmation, retain evidence
            logger.warning("Engine stop unconfirmed (%s)", type(stop_error).__name__)
            job.failed_stage = job.stage
            job.status = "maintenance_blocked"
            job.stage = "maintenance_blocked"
            job.maintenance = True
            job.error = _safe_code(stop_error)
            job.recovery.status = "blocked"
            job.recovery.guidance = (
                "无法确认旧引擎进程已停止。请保留现场，核实进程和数据状态。"
            )
            manager.enter_switch_maintenance()
            on_stage("maintenance_blocked")
            await persist_terminal()
            return

        await stage("switch")
        await _assert_no_downgrade(root, target)
        if point is not None:
            await engine_recovery.verify_recovery_point(point)
            if engine_recovery.pointer_differs_from_recovery(point):
                raise EngineSwitchError("runtime_changed")
        else:
            present, _ = await asyncio.to_thread(_pointer_snapshot, root)
            if present:
                raise EngineSwitchError("runtime_changed")
        if using_bundled:
            pointer = new_bundled_pointer(target)
        else:
            assert candidate is not None
            pointer = environments.new_pointer(
                candidate.environment_id, candidate.version
            )
        job.recovery_required = point is not None
        job.previous_pointer_present = (
            point.metadata.source.pointer_present if point is not None else False
        )
        job.publish_pointer_sha256 = hashlib.sha256(
            environments.serialize_pointer(pointer)
        ).hexdigest()
        if not await persist_ok():
            raise EngineSwitchError("storage")
        if point is not None:
            if engine_recovery.pointer_differs_from_recovery(point):
                raise EngineSwitchError("runtime_changed")
        else:
            present, _ = await asyncio.to_thread(_pointer_snapshot, root)
            if present:
                raise EngineSwitchError("runtime_changed")
        publish_attempted = True
        writer = asyncio.create_task(
            asyncio.to_thread(environments.write_pointer, root, pointer)
        )
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            # Never return to shutdown cleanup while the worker thread can
            # still replace engine-runtime.json with the candidate pointer.
            while not writer.done():
                try:
                    await asyncio.shield(writer)
                except asyncio.CancelledError:
                    continue
                except Exception:  # noqa: BLE001 - handled on restart recovery
                    break
            raise
        job.pointer_switched = True
        if not await persist_ok():
            raise EngineSwitchError("storage")

        await stage("business_verification")
        if using_bundled:
            await verify_business_runtime(
                root,
                storages,
                environment_id=None,
                version=target,
                bundled=True,
            )
        else:
            assert candidate is not None
            await verify_business_runtime(
                root,
                storages,
                environment_id=candidate.environment_id,
                version=candidate.version,
            )
        if not await asyncio.to_thread(
            engine_recovery.pointer_matches_task,
            root,
            candidate_environment_id=job.candidate_environment_id,
            candidate_version=job.candidate_version or target,
            expected_sha256=job.publish_pointer_sha256,
        ):
            raise EngineSwitchError("runtime_changed")
        job.status = "succeeded"
        job.version = target
        job.stage = "completed"
        job.recovery.status = "not_required"
        job.recovery.guidance = None
        job.maintenance = False
        on_stage("completed")
        if not await persist_terminal():
            return
        await cleanup_after_commit(point, discard_proof=True)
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

        async def conflict_blocked() -> None:
            # The durable pointer changed outside this task or its attribution
            # is ambiguous. Keep the pointer, recovery point and candidate for
            # the operator and never claim that the old data was restored.
            job.status = "maintenance_blocked"
            job.stage = "maintenance_blocked"
            job.recovery.status = "blocked"
            job.recovery.guidance = RECOVERY_CONFLICT_GUIDANCE
            job.maintenance = True
            manager.enter_switch_maintenance()
            on_stage("maintenance_blocked")
            await persist_terminal()

        if point is not None:
            if publish_attempted:
                attribution = await asyncio.to_thread(
                    engine_recovery.pointer_attribution,
                    point,
                    candidate_environment_id=job.candidate_environment_id,
                    candidate_version=job.candidate_version,
                    expected_sha256=job.publish_pointer_sha256,
                )
            else:
                differs = await asyncio.to_thread(
                    engine_recovery.pointer_differs_from_recovery, point
                )
                attribution = "foreign" if differs else "unchanged"
            if attribution == "foreign" or (
                attribution == "unchanged" and job.pointer_switched
            ):
                await conflict_blocked()
                return
            if attribution == "candidate":
                try:
                    await manager.stop_workspace_apis()

                    def restore_guard() -> None:
                        if not engine_recovery.pointer_matches_task(
                            root,
                            candidate_environment_id=job.candidate_environment_id,
                            candidate_version=job.candidate_version,
                            expected_sha256=job.publish_pointer_sha256,
                        ):
                            raise engine_recovery.RecoveryRestoreFailed(
                                "recovery_conflict"
                            )

                    with manager.switch_operator():
                        restored = await engine_recovery.restore_recovery_point(
                            point,
                            storages_by_key=storages_by_key,
                            session_factory=session_factory,
                            guard=restore_guard,
                        )
                        verification = await verify_restored_runtime(
                            root, point, storages
                        )
                    await discard_candidate()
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
                    on_stage("rolled_back")
                    if not await persist_terminal():
                        return
                    await cleanup_after_commit(point)
                except Exception as restore_error:  # noqa: BLE001 - maintenance boundary
                    conflict = (
                        getattr(restore_error, "code", None) == "recovery_conflict"
                    )
                    logger.error(
                        "引擎切换回滚失败 %s（%s）",
                        job.id,
                        getattr(restore_error, "code", type(restore_error).__name__),
                    )
                    job.status = "maintenance_blocked"
                    job.stage = "maintenance_blocked"
                    job.recovery.status = "blocked" if conflict else "failed"
                    job.recovery.guidance = (
                        RECOVERY_CONFLICT_GUIDANCE if conflict else RECOVERY_GUIDANCE
                    )
                    job.maintenance = True
                    manager.enter_switch_maintenance()
                    on_stage("maintenance_blocked")
                    await persist_terminal()
                return

        elif publish_attempted or job.pointer_switched:
            matches_candidate = await asyncio.to_thread(
                engine_recovery.pointer_matches_task,
                root,
                candidate_environment_id=job.candidate_environment_id,
                candidate_version=job.candidate_version or target,
                expected_sha256=job.publish_pointer_sha256,
            )
            if (
                not matches_candidate
                or job.recovery_required is not False
                or job.previous_pointer_present is not False
            ):
                await conflict_blocked()
                return
            # First install without an old recovery point: put back the exact
            # pointer state (usually absent) so a failed switch never leaves a
            # half-activated candidate behind.
            try:
                await manager.stop_workspace_apis()

                def retract_fresh() -> bool:
                    if not engine_recovery.pointer_matches_task(
                        root,
                        candidate_environment_id=job.candidate_environment_id,
                        candidate_version=job.candidate_version or target,
                        expected_sha256=job.publish_pointer_sha256,
                    ):
                        return False
                    _restore_pointer_snapshot(root, False, None)
                    return True

                if not await asyncio.to_thread(retract_fresh):
                    await conflict_blocked()
                    return
                await discard_candidate()
                job.status = "failed"
                job.stage = failed_stage
                job.pointer_switched = False
                job.maintenance = False
                job.recovery.status = "not_required"
                on_stage(failed_stage)
                if not await persist_terminal():
                    return
                manager.leave_switch_maintenance()
            except Exception as restore_error:  # noqa: BLE001 - maintenance boundary
                logger.error(
                    "首次安装指针回退失败 %s（%s）",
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
                await persist_terminal()
            return
        else:
            try:
                current_pointer = await asyncio.to_thread(_pointer_snapshot, root)
            except Exception:  # noqa: BLE001 - unreadable pointer is a change
                current_pointer = None
            if current_pointer is not None and current_pointer != initial_pointer:
                await conflict_blocked()
                return

        # The old pointer and data are untouched: release maintenance and
        # remove any candidate that was never activated.
        job.status = "failed"
        job.stage = failed_stage
        job.pointer_switched = False
        job.maintenance = False
        job.recovery.status = "not_required"
        await discard_candidate()
        on_stage(failed_stage)
        if not await persist_terminal():
            return
        await cleanup_after_commit(point)
