"""Controlled switch, recovery point and rollback tests (offline, temp data only)."""

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import asyncpg
from memora import manager
from memora.application import engine_recovery, engine_switch
from memora.application.engine_preflight import (
    CapabilityResult,
    CapabilityStatus,
    CompatibilityRecord,
)
from memora.application.installations import (
    Installation,
    InstallationBusy,
    InstallationService,
    InstallationStateInvalid,
    InstallationTargetLocked,
)
from memora.infrastructure.engines.basic_memory.config_store import (
    BasicMemoryConfigStore,
)
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    SharedEngineStorage,
    UserStorage,
    ensure_shared_layout,
    ensure_user_layout,
)
from memora.infrastructure.runtime import environments
from memora.infrastructure.runtime.packages import CandidateEnvironment, InstallError
from sqlalchemy.engine import make_url


async def _write_shared_pg_layout(
    root: Path, *, proof: bool, with_projects: bool = True
) -> Path:
    shared = SharedEngineStorage.for_root(root)
    ensure_shared_layout(shared)
    store = BasicMemoryConfigStore(root)
    await store.initialize(
        shared,
        shared.main_root,
        {
            "database_backend": "postgres",
            "database_url": (
                "postgresql+asyncpg://platform:secret@db.example/basic_memory_shared"
            ),
        },
    )
    if with_projects:

        class _Project:
            id = str(uuid4())
            state = "active"
            memory_project_name = "ignored"
            root_path = str(shared.main_root)
            is_default = True

        await store.sync_project_registry(
            shared, [_Project()], shared=True, reset=True, main_root=shared.main_root
        )
    deployment_url = "postgresql+asyncpg://platform:secret@db.example/platform"
    (root / "deployment.json").write_text(
        json.dumps(
            {
                "secret": "x" * 64,
                "database_url": deployment_url,
                "admin_id": str(uuid4()),
            }
        ),
        encoding="utf-8",
    )
    journal = root / "engine-provision.json"
    if proof:
        target = make_url(deployment_url).render_as_string(hide_password=True)
        journal.write_text(
            json.dumps({"target": target, "name": "memora_" + "a" * 32, "oid": 4242}),
            encoding="utf-8",
        )
    return journal


def _site_packages(env_root: Path) -> Path:
    if os.name == "nt":
        return env_root / "Lib" / "site-packages"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return env_root / "lib" / version / "site-packages"


def fake_environment(env_root: Path, version: str) -> Path:
    python = environments.environment_python(env_root)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    dist = _site_packages(env_root) / f"basic_memory-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        f"Name: basic-memory\nVersion: {version}\n", encoding="utf-8"
    )
    return python


def _record(
    *,
    verified: bool = True,
    upgrade: bool = True,
    cross_version: bool = True,
    source: str = "1.0.0",
    target: str = "1.1.0",
) -> CompatibilityRecord:
    return CompatibilityRecord(
        platform_version="0.0.2",
        source_version=source if upgrade else None,
        target_version=target,
        kind="upgrade" if upgrade else "first_install",
        mode="isolated",
        database="sqlite",
        os="test-os",
        feature_config={"embedding_model": "preflight-embed-384"},
        cross_version=cross_version,
        verified=verified,
        capabilities=[
            CapabilityResult(name="config_read", status=CapabilityStatus.PASSED)
        ],
    )


class SwitchBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        self.owner_id = str(uuid4())
        self.storage = UserStorage.for_owner(self.root, self.owner_id)
        ensure_user_layout(self.storage)
        self.project = self.storage.project_root("个人知识库")
        self.project.mkdir()
        (self.project / "周报").mkdir()
        self.note = self.project / "周报" / "本周.md"
        self.note.write_text("# 本周\n\n原始内容\n", encoding="utf-8")
        self.config = {
            "database_backend": "sqlite",
            "projects": {
                "main": {"path": str(self.project), "mode": "local"},
            },
            "default_project": "main",
        }
        self.storage.config_file.write_text(
            json.dumps(self.config, ensure_ascii=False), encoding="utf-8"
        )
        with closing(sqlite3.connect(self.storage.database)) as db:
            db.execute("CREATE TABLE project (id INTEGER, path TEXT)")
            db.execute("INSERT INTO project VALUES (1, ?)", (str(self.project),))
            db.commit()
        self.old_python = fake_environment(self.layout.legacy_root, "1.0.0")
        self.saved = (
            manager._install_requested,
            manager._platform_update,
            manager._switch_maintenance,
            set(manager._index_users),
            set(manager._maintenance),
        )
        manager.leave_switch_maintenance()
        shared = patch.object(engine_recovery, "shared_engine", return_value=False)
        shared.start()
        self.addCleanup(shared.stop)
        self.service = InstallationService(self.root, run_preflight=True)
        self.addAsyncCleanup(self.service.close)

    def tearDown(self):
        install, update, maintenance, index_users, locked = self.saved
        manager._install_requested = install
        manager._platform_update = update
        manager._switch_maintenance = maintenance
        manager._index_users.clear()
        manager._index_users.update(index_users)
        manager._maintenance.clear()
        manager._maintenance.update(locked)

    def _candidate(self, version: str = "1.1.0") -> CandidateEnvironment:
        environment_id = str(uuid4())
        root = self.layout.environment_root(environment_id)
        python = fake_environment(root, version)
        return CandidateEnvironment(
            environment_id=environment_id,
            root=root,
            python=python,
            version=version,
        )

    def _run_patches(
        self,
        candidate: CandidateEnvironment,
        *,
        record: CompatibilityRecord | None = None,
        verify_business=None,
        restore_failure: bool = False,
    ):
        record = record or _record()

        async def install(root, *, version, progress):
            return candidate

        async def preflight(self, *args, **kwargs):
            return record

        async def verify(root, storages, *, environment_id, version):
            if verify_business is not None:
                return await verify_business(
                    root, storages, environment_id=environment_id, version=version
                )
            return {"engines": len(storages)}

        class Stack:
            def __enter__(self):
                self.installer = AsyncMock(side_effect=install)
                self.preflight = AsyncMock(side_effect=preflight)
                self.verify = AsyncMock(side_effect=verify)
                self.restored = AsyncMock(return_value={"engines": 0})
                self._items = [
                    patch.object(
                        engine_switch,
                        "install_candidate_for_switch",
                        new=self.installer,
                    ),
                    patch(
                        "memora.application.engine_preflight.EnginePreflightService.preflight_candidate",
                        new=self.preflight,
                    ),
                    patch.object(
                        engine_switch,
                        "verify_business_runtime",
                        new=self.verify,
                    ),
                    patch.object(
                        engine_switch,
                        "verify_restored_runtime",
                        new=self.restored,
                    ),
                ]
                if restore_failure:
                    self._items.append(
                        patch.object(
                            engine_recovery,
                            "restore_recovery_point",
                            side_effect=engine_recovery.RecoveryRestoreFailed(
                                "restore_failed"
                            ),
                        )
                    )
                for item in self._items:
                    item.__enter__()
                return self

            def __exit__(self, *args):
                for item in reversed(self._items):
                    item.__exit__(*args)

        return Stack()

    async def _finish(self, service: InstallationService):
        await asyncio.wait_for(service._task, 20)
        return service.current


class ControlledSwitchTests(SwitchBase):
    async def test_bundled_upgrade_rolls_back_to_the_old_pointer_on_failure(self):
        bundled = self.root.parent / "bundled-upgrade"
        fake_environment(bundled, "1.1.0")
        env = dict(os.environ)
        env.pop("BMP_BUNDLED_ENGINE_DIR", None)
        env["MEMORA_BUNDLED_ENGINE_DIR"] = str(bundled)
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        before_note = self.note.read_bytes()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("pip candidate used")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(
                    side_effect=engine_switch.EngineSwitchError(
                        "business_verification_failed"
                    )
                ),
            ),
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(return_value={"engines": 0}),
            ),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
            selection = environments.active_environment(self.root)
        assert result is not None
        self.assertEqual(result.status, "rolled_back", result.error)
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertFalse(result.pointer_switched)
        self.assertIsNone(result.candidate_environment_id)
        self.assertTrue(selection.legacy)
        self.assertEqual(environments.environment_version(selection.root), "1.0.0")
        self.assertTrue(self.old_python.is_file())
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertEqual(self.note.read_bytes(), before_note)
        self.assertFalse((self.root / "engine-recovery").exists())

    async def test_default_switch_skips_preflight_and_runs_import_check(self):
        candidate = self._candidate("1.1.0")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()) as verified,
            patch(
                "memora.application.engine_preflight.EnginePreflightService.preflight_candidate",
                new=AsyncMock(side_effect=AssertionError("preflight used")),
            ),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            ),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "succeeded", result.error)
        verified.assert_awaited_once_with(candidate.python)
        stages = [event.stage for event in result.events]
        self.assertIn("backup_verification", stages)
        self.assertIn("capability_verification", stages)
        selection = environments.active_environment(self.root)
        self.assertFalse(selection.legacy)
        self.assertEqual(selection.environment_id, candidate.environment_id)
        self.assertEqual(selection.version, "1.1.0")

    async def test_default_switch_keeps_recovery_point_rollback_contract(self):
        candidate = self._candidate("1.1.0")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(
                    side_effect=engine_switch.EngineSwitchError(
                        "business_verification_failed"
                    )
                ),
            ),
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(return_value={"engines": 0}),
            ),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "rolled_back", result.error)
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertEqual(result.recovery.status, "restored")
        self.assertFalse(candidate.root.exists())
        selection = environments.active_environment(self.root)
        self.assertTrue(selection.legacy)
        self.assertTrue(self.old_python.is_file())
        self.assertIn("原始内容", self.note.read_text(encoding="utf-8"))

    async def test_service_rejects_non_pinned_target_before_creating_job(self):
        with self._run_patches(self._candidate("1.1.0")) as stack:
            with self.assertRaises(InstallationTargetLocked):
                await self.service.start("upgrade", "0.9.0")
            stack.installer.assert_not_awaited()
        self.assertIsNone(self.service._task)
        self.assertIsNone(self.service.current)
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_execute_switch_keeps_second_non_pinned_target_validation(self):
        job = Installation(action="upgrade", target="0.9.0")

        async def persist() -> None:
            return None

        await engine_switch.execute_switch(
            self.root,
            job,
            progress=lambda *args, **kwargs: None,
            on_stage=lambda stage: None,
            persist=persist,
            run_preflight=False,
        )
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error, "version_locked")
        self.assertEqual(job.failed_stage, "candidate_install")
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_missing_target_resolves_to_pinned_and_is_idempotent(self):
        candidate = self._candidate("1.1.0")
        with (
            self._run_patches(candidate) as stack,
            patch.object(
                engine_switch.packages,
                "releases",
                new=AsyncMock(return_value=["1.1.0"]),
            ) as releases,
        ):
            first = await self.service.start("upgrade", None, "latest-key")
            second = await self.service.start("upgrade", None, "latest-key")
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.target, "1.1.0")
            result = await self._finish(self.service)
        releases.assert_not_awaited()
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(result.target, "1.1.0")
        self.assertEqual(result.candidate_version, "1.1.0")
        self.assertEqual(result.version, "1.1.0")
        self.assertEqual(stack.installer.await_count, 1)

    async def test_candidate_stage_keeps_running_engine_and_local_writes(self):
        candidate = self._candidate("1.1.0")
        entered = asyncio.Event()
        finish = asyncio.Event()
        key = self.storage.engine_start_dir

        class Process:
            returncode: int | None = None

            def terminate(self) -> None:
                self.returncode = -15

            async def wait(self) -> int:
                assert self.returncode is not None
                return self.returncode

            def kill(self) -> None:
                self.returncode = -9

        running_process = Process()
        manager._api_processes[key] = running_process
        manager._ports[key] = 4343
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)
        self.addCleanup(manager._runtime()._stop_pending.pop, key, None)

        async def install(root, *, version, progress):
            entered.set()
            await finish.wait()
            return candidate

        async def preflight(self, *args, **kwargs):
            return _record()

        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=install),
            ),
            patch(
                "memora.application.engine_preflight.EnginePreflightService.preflight_candidate",
                new=AsyncMock(side_effect=preflight),
            ),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            ),
        ):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(entered.wait(), 2)
            self.assertFalse(manager.switch_maintenance_active())
            running = await manager.ensure_api_server(self.storage, self.root)
            self.assertEqual(running, {"running": True, "url": "http://127.0.0.1:4343"})
            # Local note writes are not blocked yet: the switch window has not
            # begun and the recovery point has not been created.
            self.note.write_text("# 本周\n\n候选预检期间写入\n", encoding="utf-8")
            self.assertIn("候选预检期间写入", self.note.read_text(encoding="utf-8"))
            finish.set()
            result = await self._finish(self.service)
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(running_process.returncode, -15)
        self.assertNotIn(key, manager._api_processes)
        self.assertNotIn(key, manager._ports)

    async def test_successful_switch_uses_exact_candidate_environment(self):
        candidate = self._candidate("1.1.0")
        # A different verified-looking directory must never be selected.
        other_id = str(uuid4())
        fake_environment(self.layout.environment_root(other_id), "1.1.0")
        with self._run_patches(candidate):
            job = await self.service.start("upgrade", "1.1.0", "key-success")
            self.assertEqual(job.status, "running")
            self.assertEqual(job.idempotency_key, "key-success")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(result.stage, "completed")
        self.assertEqual(result.version, "1.1.0")
        self.assertEqual(result.previous_version, "1.0.0")
        self.assertEqual(result.candidate_environment_id, candidate.environment_id)
        self.assertFalse(result.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        selection = environments.active_environment(self.root)
        self.assertFalse(selection.legacy)
        self.assertEqual(selection.environment_id, candidate.environment_id)
        self.assertEqual(selection.version, "1.1.0")
        self.assertTrue(self.old_python.is_file())
        self.assertTrue(candidate.root.exists())
        stages = [event.stage for event in result.events]
        for expected in (
            "candidate_install",
            "capability_verification",
            "backup_verification",
            "stop_old_process",
            "switch",
            "business_verification",
            "completed",
        ):
            self.assertIn(expected, stages)
        self.assertEqual(
            list((self.root / "engine-recovery").glob("*"))
            if (self.root / "engine-recovery").exists()
            else [],
            [],
        )

    async def test_idempotency_key_returns_the_same_job_without_resubmitting(self):
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate) as stack:
            first = await self.service.start("upgrade", "1.1.0", "same-key")
            second = await self.service.start("upgrade", "1.1.0", "same-key")
            self.assertEqual(first.id, second.id)
            with self.assertRaises(InstallationBusy):
                await self.service.start("install", "1.1.0", "same-key")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(stack.installer.await_count, 1)

    async def test_resource_conflict_is_reported_busy(self):
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate):
            await self.service.start("upgrade", "1.1.0")
            with self.assertRaises(Exception) as caught:
                await self.service.start("upgrade", "1.1.0")
            self.assertEqual(type(caught.exception).__name__, "InstallationBusy")
            await self._finish(self.service)

    async def test_preflight_unverified_never_switches_and_deletes_candidate(self):
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate, record=_record(verified=False)):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_stage, "capability_verification")
        self.assertEqual(result.error, "preflight_unverified")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(candidate.root.exists())
        self.assertTrue(environments.active_environment(self.root).legacy)
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_upgrade_without_cross_version_never_switches(self):
        candidate = self._candidate("1.1.0")
        record = _record(
            verified=True,
            upgrade=True,
            cross_version=False,
            source="1.1.0",
            target="1.1.0",
        )
        with self._run_patches(candidate, record=record):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_stage, "capability_verification")
        self.assertEqual(result.error, "cross_version_unverified")
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_corrupted_pointer_blocks_the_switch(self):
        self.layout.pointer_file.write_text("{", encoding="utf-8")
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate) as stack:
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
            stack.installer.assert_not_awaited()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error, "runtime_selection_invalid")
            self.assertEqual(result.failed_stage, "candidate_install")
            self.assertEqual(self.layout.pointer_file.read_text(encoding="utf-8"), "{")

    async def test_no_verifiable_recovery_point_blocks_the_switch(self):
        self.storage.config_file.write_text(
            json.dumps(
                {
                    **self.config,
                    "database_backend": "postgres",
                    "database_url": "postgresql+asyncpg://u:p@localhost/db",
                }
            ),
            encoding="utf-8",
        )
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_postgres_deployment_without_workspace_config_refuses_switch(self):
        self.storage.config_file.unlink()
        candidate = self._candidate("1.1.0")
        with (
            patch.dict(
                os.environ,
                {
                    "MEMORA_DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
                    "MEMORA_SECRET_KEY": "x" * 48,
                    "MEMORA_ENGINE_MODE": "isolated",
                },
            ),
            self._run_patches(candidate),
        ):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_business_failure_rolls_back_pointer_database_config_and_files(
        self,
    ):
        candidate = self._candidate("1.1.0")
        if os.name != "nt":
            os.chmod(self.note, 0o640)
        before_config = self.storage.config_file.read_bytes()
        before_note = self.note.read_bytes()

        async def fail_after_mutation(root, storages, *, environment_id, version):
            # The candidate pointer was already switched; the new engine rewrote
            # files/config/database before business verification failed.
            self.assertEqual(
                environments.active_environment(self.root).environment_id,
                environment_id,
            )
            self.storage.config_file.write_text(
                json.dumps({"database_backend": "sqlite", "projects": {}}),
                encoding="utf-8",
            )
            self.note.write_text("# 被改写\n\n新版本内容\n", encoding="utf-8")
            if os.name != "nt":
                os.chmod(self.note, 0o600)
            (self.storage.basic_memory_dir / "memory.db-journal").write_bytes(
                b"journal"
            )
            with closing(sqlite3.connect(self.storage.database)) as db:
                db.execute("UPDATE project SET path='changed'")
                db.commit()
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with self._run_patches(candidate, verify_business=fail_after_mutation):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "rolled_back", result.error)
        self.assertEqual(result.stage, "rolled_back")
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertEqual(result.recovery.status, "restored")
        self.assertFalse(result.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertFalse(result.pointer_switched)
        self.assertIsNone(result.candidate_environment_id)
        self.assertFalse(candidate.root.exists())
        selection = environments.active_environment(self.root)
        self.assertTrue(selection.legacy)
        self.assertTrue(self.old_python.is_file())
        self.assertEqual(self.storage.config_file.read_bytes(), before_config)
        self.assertEqual(self.note.read_bytes(), before_note)
        self.assertFalse((self.storage.basic_memory_dir / "memory.db-journal").exists())
        if os.name != "nt":
            self.assertEqual(self.note.stat().st_mode & 0o777, 0o640)
        with closing(sqlite3.connect(self.storage.database)) as db:
            row = db.execute("SELECT path FROM project").fetchone()
        self.assertEqual(row, (str(self.project),))
        self.assertNotIn(str(self.root), result.recovery.guidance or "")
        self.assertNotIn(str(self.root), json.dumps(result.model_dump(mode="json")))

    async def test_rollback_failure_enters_maintenance_blocked_with_guidance(self):
        candidate = self._candidate("1.1.0")

        async def fail_verification(*args, **kwargs):
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with self._run_patches(
            candidate,
            verify_business=fail_verification,
            restore_failure=True,
        ):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertEqual(result.stage, "maintenance_blocked")
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(result.recovery.status, "failed")
        guidance = result.recovery.guidance or ""
        self.assertIn("维护阻断", guidance)
        self.assertNotIn(str(self.root), guidance)
        self.assertNotIn("password", guidance.lower())
        self.assertNotIn("secret", guidance.lower())
        self.assertTrue(
            (self.root / "engine-recovery" / result.id).is_dir(),
            "the recovery point must remain available to the operator",
        )
        # A new submission is refused while maintenance is blocked.
        with self.assertRaises(InstallationBusy):
            await self.service.start("upgrade", "1.1.0", "another-key")

    async def test_external_pointer_after_backup_blocks_without_restoring_site(
        self,
    ):
        candidate = self._candidate()
        pointer_payload = environments.new_bundled_pointer("1.2.0").model_dump_json()
        note_before = self.note.read_bytes()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)

        async def write_pointer(*args, **kwargs):
            self.layout.pointer_file.write_text(pointer_payload, encoding="utf-8")

        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(side_effect=AssertionError("verification ran")),
            ),
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(side_effect=AssertionError("restore ran")),
            ),
            patch.object(manager, "stop_workspace_apis", side_effect=write_pointer),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertEqual(result.stage, "maintenance_blocked")
        self.assertEqual(result.error, "version_incompatible")
        self.assertEqual(result.failed_stage, "switch")
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(result.recovery.status, "blocked")
        self.assertIn("维护阻断", result.recovery.guidance or "")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), pointer_payload)
        self.assertTrue(candidate.root.exists())
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())
        self.assertEqual(self.note.read_bytes(), note_before)
        with closing(sqlite3.connect(self.storage.database)) as db:
            self.assertEqual(
                db.execute("SELECT path FROM project").fetchone(),
                (str(self.project),),
            )

    async def test_foreign_pointer_with_existing_old_pointer_is_not_restored(self):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        note_before = self.note.read_bytes()
        candidate = self._candidate("1.1.0")
        pointer_payload = environments.new_bundled_pointer("1.2.0").model_dump_json()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)

        async def write_pointer(*args, **kwargs):
            self.layout.pointer_file.write_text(pointer_payload, encoding="utf-8")

        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(side_effect=AssertionError("verification ran")),
            ),
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(side_effect=AssertionError("restore ran")),
            ),
            patch.object(manager, "stop_workspace_apis", side_effect=write_pointer),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertEqual(result.error, "version_incompatible")
        self.assertTrue(result.maintenance)
        self.assertEqual(result.recovery.status, "blocked")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), pointer_payload)
        self.assertTrue(candidate.root.exists())
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())
        self.assertEqual(self.note.read_bytes(), note_before)

    async def test_business_failure_restores_exact_old_pointer_and_data(self):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        old_bytes = self.layout.pointer_file.read_bytes()
        note_before = self.note.read_bytes()
        candidate = self._candidate("1.1.0")

        async def fail_and_modify(*args, **kwargs):
            self.note.write_text("# 新版本改写\n", encoding="utf-8")
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with self._run_patches(candidate, verify_business=fail_and_modify):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(result.status, "rolled_back", result.error)
        self.assertEqual(result.recovery.status, "restored")
        self.assertEqual(result.version, "1.0.0")
        self.assertEqual(self.layout.pointer_file.read_bytes(), old_bytes)
        self.assertEqual(self.note.read_bytes(), note_before)
        self.assertFalse(candidate.root.exists())
        self.assertFalse((self.root / "engine-recovery").exists())

    async def test_external_bundled_same_version_before_publish_blocks(self):
        bundled = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake_environment(bundled, "1.1.0")
        env = dict(os.environ)
        env.pop("BMP_BUNDLED_ENGINE_DIR", None)
        env["MEMORA_BUNDLED_ENGINE_DIR"] = str(bundled)
        foreign = environments.serialize_pointer(
            environments.new_bundled_pointer("1.1.0")
        )
        calls = []

        async def stop():
            if not calls:
                self.layout.pointer_file.write_bytes(foreign)
                self.note.write_bytes(b"foreign")
            calls.append(1)

        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(manager, "stop_workspace_apis", side_effect=stop),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(side_effect=AssertionError("restore ran")),
            ),
            patch.object(
                environments, "write_pointer", wraps=environments.write_pointer
            ) as publish,
        ):
            await service.start("upgrade", "1.1.0")
            result = await self._finish(service)
        publish.assert_not_called()
        self.assertEqual(result.status, "maintenance_blocked", result.error)
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(result.recovery.status, "blocked")
        self.assertIn("维护阻断", result.recovery.guidance or "")
        self.assertEqual(self.layout.pointer_file.read_bytes(), foreign)
        self.assertEqual(self.note.read_bytes(), b"foreign")
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())
        self.assertIsNone(await service.ensure_pinned_engine())

    async def test_external_higher_pointer_during_rollback_stop_blocks(self):
        candidate = self._candidate("1.1.0")
        foreign = environments.serialize_pointer(
            environments.new_bundled_pointer("1.2.0")
        )

        async def stop():
            if self.layout.pointer_file.exists():
                self.layout.pointer_file.write_bytes(foreign)
                self.note.write_bytes(b"foreign")

        async def fail(*args, **kwargs):
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with (
            self._run_patches(candidate, verify_business=fail),
            patch.object(manager, "stop_workspace_apis", side_effect=stop) as stops,
        ):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)
        self.assertEqual(stops.await_count, 2)
        self.assertEqual(result.status, "maintenance_blocked", result.error)
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(result.recovery.status, "blocked")
        self.assertIn("维护阻断", result.recovery.guidance or "")
        self.assertEqual(self.layout.pointer_file.read_bytes(), foreign)
        self.assertEqual(self.note.read_bytes(), b"foreign")
        self.assertTrue(candidate.root.exists())
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())
        with closing(sqlite3.connect(self.storage.database)) as db:
            self.assertEqual(
                db.execute("SELECT path FROM project").fetchone(),
                (str(self.project),),
            )
        self.assertIsNone(await self.service.ensure_pinned_engine())

    async def test_publish_intent_persist_failure_does_not_publish_pointer(self):
        candidate = self._candidate("1.1.0")
        service = self.service
        original_write = service._write

        def fail_intent(job):
            if (
                job.status == "running"
                and job.publish_pointer_sha256 is not None
                and not job.pointer_switched
            ):
                raise OSError("disk full")
            original_write(job)

        with (
            self._run_patches(candidate),
            patch.object(service, "_write", side_effect=fail_intent),
            patch.object(
                environments, "write_pointer", wraps=environments.write_pointer
            ) as publish,
        ):
            await service.start("upgrade", "1.1.0")
            result = await self._finish(service)
        publish.assert_not_called()
        self.assertEqual(result.status, "failed", result.error)
        self.assertEqual(result.error, "storage")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(result.maintenance)
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertFalse(candidate.root.exists())
        self.assertFalse((self.root / "engine-recovery").exists())

    async def test_success_terminal_write_failure_keeps_maintenance_site(self):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        old_bytes = self.layout.pointer_file.read_bytes()
        candidate = self._candidate("1.1.0")
        service = self.service
        original_write = service._write
        failed = []

        def fail_success(job):
            if job.status == "succeeded":
                failed.append(job.id)
                raise OSError("disk full")
            original_write(job)

        async def valid_change(*args, **kwargs):
            self.note.write_bytes(b"post-switch")
            return {"engines": 1}

        with (
            self._run_patches(candidate, verify_business=valid_change),
            patch.object(service, "_write", side_effect=fail_success),
        ):
            await service.start("upgrade", "1.1.0")
            result = await self._finish(service)
        self.assertTrue(failed)
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(self.note.read_bytes(), b"post-switch")
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.environment_id, candidate.environment_id)
        self.assertTrue(candidate.root.exists())
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())
        self.assertNotEqual(self.layout.pointer_file.read_bytes(), old_bytes)
        self.assertIsNone(await service.ensure_pinned_engine())
        restart = InstallationService(self.root)
        self.addAsyncCleanup(restart.close)
        await restart.recover()
        self.assertEqual(restart.current.status, "maintenance_blocked")
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(self.note.read_bytes(), b"post-switch")
        self.assertTrue(candidate.root.exists())
        self.assertTrue((self.root / "engine-recovery" / result.id).is_dir())

    async def test_continuous_terminal_write_failure_restores_on_restart(self):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        old_bytes = self.layout.pointer_file.read_bytes()
        original = self.note.read_bytes()
        candidate = self._candidate("1.1.0")
        service = self.service
        original_write = service._write

        def fail_terminal(job):
            if job.status in {"succeeded", "maintenance_blocked"}:
                raise OSError("disk full")
            original_write(job)

        async def valid_change(*args, **kwargs):
            self.note.write_bytes(b"post-switch")
            return {"engines": 1}

        with (
            self._run_patches(candidate, verify_business=valid_change),
            patch.object(service, "_write", side_effect=fail_terminal),
        ):
            await service.start("upgrade", "1.1.0")
            await self._finish(service)
        saved = Installation.model_validate_json(
            (self.root / "installation.json").read_bytes()
        )
        self.assertEqual(
            (saved.status, saved.stage, saved.recovery.status),
            ("running", "business_verification", "verified"),
        )
        restart = InstallationService(self.root)
        self.addAsyncCleanup(restart.close)
        with patch.object(
            engine_switch,
            "verify_restored_runtime",
            new=AsyncMock(return_value={"engines": 0}),
        ):
            await restart.recover()
        job = restart.current
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.recovery.status, "restored")
        self.assertEqual(self.layout.pointer_file.read_bytes(), old_bytes)
        self.assertEqual(self.note.read_bytes(), original)
        self.assertFalse(candidate.root.exists())
        self.assertFalse((self.root / "engine-recovery" / job.id).exists())
        self.assertFalse(manager.switch_maintenance_active())


class FreshInstallSwitchTests(unittest.IsolatedAsyncioTestCase):
    """First-install switch tests with package installation and import checks stubbed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "data"
        self.root.mkdir()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        self.bundled = self.base / "bundled-engine"
        self.saved = (
            manager._install_requested,
            manager._platform_update,
            manager._switch_maintenance,
            set(manager._index_users),
            set(manager._maintenance),
        )
        manager.leave_switch_maintenance()
        shared = patch.object(engine_recovery, "shared_engine", return_value=False)
        shared.start()
        self.addCleanup(shared.stop)

    def tearDown(self):
        install, update, maintenance, index_users, locked = self.saved
        manager._install_requested = install
        manager._platform_update = update
        manager._switch_maintenance = maintenance
        manager._index_users.clear()
        manager._index_users.update(index_users)
        manager._maintenance.clear()
        manager._maintenance.update(locked)

    def _env(self, values: dict[str, str]):
        env = dict(os.environ)
        env.pop("MEMORA_BUNDLED_ENGINE_DIR", None)
        env.pop("BMP_BUNDLED_ENGINE_DIR", None)
        env.update(values)
        return patch.dict(os.environ, env, clear=True)

    def _candidate(self, version: str = "1.1.0") -> CandidateEnvironment:
        environment_id = str(uuid4())
        root = self.layout.environment_root(environment_id)
        python = fake_environment(root, version)
        return CandidateEnvironment(
            environment_id=environment_id,
            root=root,
            python=python,
            version=version,
        )

    async def test_first_install_skips_preflight_and_empty_recovery_point(self):
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()) as verified,
            patch(
                "memora.application.engine_preflight.EnginePreflightService.preflight_candidate",
                new=AsyncMock(side_effect=AssertionError("preflight used")),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(result.previous_version, None)
        self.assertEqual(result.version, "1.1.0")
        verified.assert_awaited_once_with(candidate.python)
        stages = [event.stage for event in result.events]
        self.assertNotIn("backup_verification", stages)
        self.assertIn("business_verification", stages)
        self.assertFalse(result.maintenance)
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.source, "managed")
        self.assertEqual(pointer.environment_id, candidate.environment_id)
        self.assertFalse((self.root / "engine-recovery").exists())

    async def test_first_install_uses_bundled_engine_without_downloading(self):
        fake_environment(self.bundled, "1.1.0")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({"MEMORA_BUNDLED_ENGINE_DIR": str(self.bundled)}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("pip candidate used")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()) as verified,
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
            selection = environments.active_environment(self.root)
        assert result is not None
        self.assertEqual(result.status, "succeeded", result.error)
        verified.assert_awaited_once_with(environments.environment_python(self.bundled))
        self.assertIsNone(result.candidate_environment_id)
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.source, "bundled")
        self.assertIsNone(pointer.environment_id)
        self.assertTrue(selection.bundled)
        self.assertEqual(selection.version, "1.1.0")

    async def test_first_install_failure_rolls_back_pointer_and_candidate(self):
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(
                    side_effect=engine_switch.EngineSwitchError(
                        "business_verification_failed"
                    )
                ),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertFalse(self.layout.pointer_file.exists())

    async def test_postgres_config_without_first_install_proof_is_refused(self):
        # A hand-made PostgreSQL config without the wizard provisioning proof
        # must not be assumed empty: it takes the recovery-point path and is
        # refused safely.
        user_storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(user_storage)
        user_storage.config_file.write_text(
            json.dumps({"database_backend": "postgres", "projects": {}}),
            encoding="utf-8",
        )
        (self.root / "deployment.json").write_text(
            json.dumps(
                {
                    "secret": "x" * 64,
                    "database_url": "postgresql+asyncpg://u:p@db:5432/platform",
                    "admin_id": user_storage.owner_id,
                }
            ),
            encoding="utf-8",
        )
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_shared_pg_wizard_proof_allows_first_install_and_restart(self):
        journal = await _write_shared_pg_layout(
            self.root, proof=True, with_projects=True
        )
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(result.action, "install")
        self.assertNotIn("backup_verification", [e.stage for e in result.events])
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.environment_id, candidate.environment_id)
        self.assertFalse(journal.exists())
        # Same-version restart: active pointer is at the pin, no download.
        restarted = InstallationService(self.root)
        self.addAsyncCleanup(restarted.close)
        await restarted.recover()
        with (
            patch.dict(
                os.environ,
                {
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith(("MEMORA_", "BMP_"))
                }
                | {"MEMORA_AUTO_SYNC_ENGINE": "1"},
                clear=True,
            ),
            patch.object(
                engine_switch,
                "execute_switch",
                new=AsyncMock(side_effect=AssertionError("restart synced")),
            ),
        ):
            self.assertIsNone(await restarted.ensure_pinned_engine())

    async def test_shared_pg_config_without_proof_is_refused(self):
        await _write_shared_pg_layout(self.root, proof=False, with_projects=True)
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_shared_pg_proof_without_projects_also_allows_first_install(self):
        journal = await _write_shared_pg_layout(
            self.root, proof=True, with_projects=False
        )
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertFalse(journal.exists())

    async def test_shared_pg_proof_does_not_bypass_existing_pointer(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        self.layout.pointer_file.write_text(
            environments.new_bundled_pointer("1.0.0").model_dump_json(),
            encoding="utf-8",
        )
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.version, "1.0.0")
        self.assertTrue(journal.is_file())

    async def test_shared_pg_proof_does_not_skip_recovery_for_old_environment(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        fake_environment(self.layout.legacy_root, "1.0.0")
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertTrue(journal.is_file())

    async def test_switch_refuses_downgrade_of_higher_bundled_pointer(self):
        bundled = self.base / "bundled-low"
        fake_environment(bundled, "1.1.0")
        self.layout.pointer_file.write_text(
            environments.new_bundled_pointer("1.2.0").model_dump_json(),
            encoding="utf-8",
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({"MEMORA_BUNDLED_ENGINE_DIR": str(bundled)}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("installer ran")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "version_incompatible")
        self.assertEqual(result.failed_stage, "candidate_install")
        self.assertFalse(result.maintenance)
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.version, "1.2.0")

    async def test_switch_refuses_downgrade_of_higher_managed_environment(self):
        environment_id = str(uuid4())
        fake_environment(self.layout.environment_root(environment_id), "2.0.0")
        self.layout.pointer_file.write_text(
            environments.new_pointer(environment_id, "2.0.0").model_dump_json(),
            encoding="utf-8",
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("installer ran")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "version_incompatible")
        self.assertFalse(result.maintenance)
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.version, "2.0.0")

    async def test_switch_rechecks_downgrade_before_writing_pointer(self):
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        pointer_payload = environments.new_bundled_pointer("1.2.0").model_dump_json()

        async def write_newer_pointer(python):
            self.layout.pointer_file.write_text(pointer_payload, encoding="utf-8")

        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(
                engine_switch,
                "_verify_import",
                new=AsyncMock(side_effect=write_newer_pointer),
            ),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(side_effect=AssertionError("verification ran")),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "version_incompatible")
        self.assertEqual(result.failed_stage, "switch")
        self.assertFalse(result.maintenance)
        self.assertFalse(candidate.root.exists())
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.version, "1.2.0")

    async def test_import_probe_subprocess_drops_retry_and_platform_env(self):
        with tempfile.TemporaryDirectory() as other:
            work = Path(other)
            (work / "basic_memory.py").write_text(
                "import json, os, pathlib\n"
                "pathlib.Path('seen.json').write_text(\n"
                "    json.dumps(dict(os.environ)), encoding='utf-8')\n",
                encoding="utf-8",
            )
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("MEMORA_", "BMP_", "PIP_"))
            }
            env.update(
                {
                    "MEMORA_ENGINE_RETRY_JOB_ID": str(uuid4()),
                    "BMP_ENGINE_RETRY_JOB_ID": str(uuid4()),
                    "MEMORA_SECRET_KEY": "synthetic-secret",
                    "OPENAI_API_KEY": "synthetic-key",
                }
            )
            prior = Path.cwd()
            try:
                os.chdir(work)
                with patch.dict(os.environ, env, clear=True):
                    await engine_switch._verify_import(Path(sys.executable))
            finally:
                os.chdir(prior)
            seen = json.loads((work / "seen.json").read_text(encoding="utf-8"))
            self.assertFalse(
                [key for key in seen if key.endswith("ENGINE_RETRY_JOB_ID")]
            )
            self.assertNotIn("MEMORA_SECRET_KEY", seen)
            self.assertNotIn("OPENAI_API_KEY", seen)

    async def test_existing_postgres_engine_data_without_recovery_point_is_refused(
        self,
    ):
        user_storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(user_storage)
        user_storage.config_file.write_text(
            json.dumps(
                {
                    "database_backend": "postgres",
                    "projects": {"main": {"mode": "cloud"}},
                }
            ),
            encoding="utf-8",
        )
        (self.root / "deployment.json").write_text(
            json.dumps(
                {
                    "secret": "x" * 64,
                    "database_url": "postgresql+asyncpg://u:p@db:5432/platform",
                    "admin_id": user_storage.owner_id,
                }
            ),
            encoding="utf-8",
        )
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(result.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertFalse(candidate.root.exists())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_pg_database_verification_failure_refuses_first_install(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        journal_bytes = journal.read_bytes()
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=False
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertFalse(result.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertEqual(journal.read_bytes(), journal_bytes)
        self.assertFalse(candidate.root.exists())
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])
        saved = json.loads(
            (self.root / "installation.json").read_text(encoding="utf-8")
        )
        self.assertEqual(saved["id"], result.id)
        self.assertEqual(saved["status"], "failed")

    async def test_pg_candidate_download_failure_allows_explicit_retry(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        first = InstallationService(self.root)
        self.addAsyncCleanup(first.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=InstallError("network")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            await first.start("install", "1.1.0")
            await asyncio.wait_for(first._task, 20)
            failed = first.current
        assert failed is not None
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error, "network")
        self.assertEqual(failed.failed_stage, "candidate_install")
        self.assertFalse(failed.pointer_switched)
        self.assertIsNone(failed.candidate_environment_id)
        self.assertEqual(failed.recovery.status, "not_required")
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertTrue(journal.is_file())
        first_id = failed.id
        retry = InstallationService(self.root)
        self.addAsyncCleanup(retry.close)
        await retry.recover()
        candidate = self._candidate()
        with (
            self._env(
                {
                    "MEMORA_AUTO_SYNC_ENGINE": "1",
                    "MEMORA_ENGINE_RETRY_JOB_ID": first_id,
                }
            ),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            ),
        ):
            job = await retry.ensure_pinned_engine()
            self.assertIsNotNone(job)
            await asyncio.wait_for(retry._task, 20)
            result = retry.current
        assert result is not None
        self.assertNotEqual(result.id, first_id)
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(result.action, "install")
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.environment_id, candidate.environment_id)
        self.assertFalse(journal.exists())

    async def test_pg_touched_database_loses_proof_for_explicit_retry(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        db_touched = False

        def verify(*args, **kwargs):
            return not db_touched

        async def touch_and_fail(*args, **kwargs):
            nonlocal db_touched
            db_touched = True
            raise engine_switch.EngineSwitchError("business_verification_failed")

        candidate = self._candidate()
        first = InstallationService(self.root)
        self.addAsyncCleanup(first.close)
        with (
            self._env({}),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", side_effect=verify
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch, "verify_business_runtime", side_effect=touch_and_fail
            ),
        ):
            await first.start("install", "1.1.0")
            await asyncio.wait_for(first._task, 20)
            failed = first.current
        assert failed is not None
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error, "business_verification_failed")
        self.assertFalse(failed.pointer_switched)
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertTrue(journal.is_file())
        self.assertFalse(candidate.root.exists())
        first_id = failed.id
        retry = InstallationService(self.root)
        self.addAsyncCleanup(retry.close)
        await retry.recover()
        new_candidate = self._candidate()
        with (
            self._env(
                {
                    "MEMORA_AUTO_SYNC_ENGINE": "1",
                    "MEMORA_ENGINE_RETRY_JOB_ID": first_id,
                }
            ),
            patch.object(engine_recovery, "shared_engine", return_value=True),
            patch.object(
                environments, "_verify_first_install_database", side_effect=verify
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=new_candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
        ):
            job = await retry.ensure_pinned_engine()
            self.assertIsNotNone(job)
            await asyncio.wait_for(retry._task, 20)
            result = retry.current
        assert result is not None
        self.assertNotEqual(result.id, first_id)
        self.assertEqual(result.action, "upgrade")
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "recovery_point_unavailable")
        self.assertEqual(result.failed_stage, "backup_verification")
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertTrue(journal.is_file())
        self.assertFalse(new_candidate.root.exists())
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])

    async def test_fresh_switch_foreign_pointer_after_write_blocks_maintenance(self):
        candidate = self._candidate()
        pointer_payload = environments.new_bundled_pointer("1.2.0").model_dump_json()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)

        async def replace_and_fail(*args, **kwargs):
            self.layout.pointer_file.write_text(pointer_payload, encoding="utf-8")
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                side_effect=replace_and_fail,
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertEqual(result.stage, "maintenance_blocked")
        self.assertEqual(result.error, "business_verification_failed")
        self.assertTrue(result.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(result.recovery.status, "blocked")
        self.assertIn("维护阻断", result.recovery.guidance or "")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), pointer_payload)
        self.assertTrue(candidate.root.exists())

    async def test_fresh_restart_after_pointer_write_before_snapshot_restores(self):
        candidate = self._candidate()
        pointer = environments.new_pointer(candidate.environment_id, candidate.version)
        await asyncio.to_thread(
            environments.write_pointer,
            self.root,
            pointer,
        )
        publish_sha = hashlib.sha256(
            environments.serialize_pointer(pointer)
        ).hexdigest()
        stale = Installation(
            id=str(uuid4()),
            action="install",
            target="1.1.0",
            status="running",
            stage="switch",
            pointer_switched=False,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
            recovery_required=False,
            previous_pointer_present=False,
            publish_pointer_sha256=publish_sha,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with patch.object(
            engine_switch,
            "install_candidate_for_switch",
            new=AsyncMock(side_effect=AssertionError("must not replay")),
        ):
            await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.recovery.status, "restored")
        self.assertFalse(job.pointer_switched)
        self.assertFalse(job.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertFalse(candidate.root.exists())
        self.assertTrue(self.layout.environments_root.is_dir())

    async def test_same_version_bundled_clears_stale_provision_journal(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        fake_environment(self.bundled, "1.1.0")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env(
                {
                    "MEMORA_AUTO_SYNC_ENGINE": "1",
                    "MEMORA_BUNDLED_ENGINE_DIR": str(self.bundled),
                }
            ),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ) as verify,
            patch.object(
                engine_switch,
                "execute_switch",
                new=AsyncMock(side_effect=AssertionError("switch ran")),
            ),
        ):
            result = await service.ensure_pinned_engine()
        self.assertIsNone(result)
        self.assertFalse(journal.exists())
        verify.assert_not_called()
        self.assertFalse(environments.first_install_proof(self.root))
        self.assertTrue(
            engine_switch.switch_requires_recovery_point(
                self.root, [SharedEngineStorage.for_root(self.root)], None
            )
        )

    async def test_bundled_first_install_failure_rolls_back_bundled_pointer(self):
        fake_environment(self.bundled, "1.1.0")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            self._env({"MEMORA_BUNDLED_ENGINE_DIR": str(self.bundled)}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("pip candidate used")),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(
                engine_switch,
                "verify_business_runtime",
                new=AsyncMock(
                    side_effect=engine_switch.EngineSwitchError(
                        "business_verification_failed"
                    )
                ),
            ),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(service._task, 20)
            result = service.current
        assert result is not None
        self.assertEqual(result.status, "rolled_back", result.error)
        self.assertEqual(result.error, "business_verification_failed")
        self.assertEqual(result.failed_stage, "business_verification")
        self.assertEqual(result.recovery.status, "restored")
        self.assertFalse(result.pointer_switched)
        self.assertFalse(result.maintenance)
        self.assertIsNone(environments.read_pointer(self.root))
        self.assertFalse(self.layout.pointer_file.exists())
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])

    async def test_fresh_bundled_restart_after_pointer_write_restores(self):
        fake_environment(self.bundled, "1.1.0")
        pointer = environments.new_bundled_pointer("1.1.0")
        publish_sha = hashlib.sha256(
            environments.serialize_pointer(pointer)
        ).hexdigest()
        with self._env({"MEMORA_BUNDLED_ENGINE_DIR": str(self.bundled)}):
            await asyncio.to_thread(
                environments.write_pointer,
                self.root,
                pointer,
            )
        stale = Installation(
            id=str(uuid4()),
            action="install",
            target="1.1.0",
            status="running",
            stage="switch",
            pointer_switched=False,
            candidate_environment_id=None,
            candidate_version="1.1.0",
            recovery_required=False,
            previous_pointer_present=False,
            publish_pointer_sha256=publish_sha,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.recovery.status, "restored")
        self.assertFalse(job.pointer_switched)
        self.assertFalse(job.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertIsNone(environments.read_pointer(self.root))


class RecoverInterruptedSwitchTests(SwitchBase):
    async def test_restart_during_switch_without_recovery_point_blocks_maintenance(
        self,
    ):
        stale = Installation(
            id=str(uuid4()),
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="switch",
            pointer_switched=False,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "maintenance_blocked")
        self.assertEqual(job.stage, "maintenance_blocked")
        self.assertEqual(job.interrupted_stage, "switch")
        self.assertTrue(job.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(job.recovery.status, "failed")
        self.assertIn("维护阻断", job.recovery.guidance or "")

    async def test_restart_before_pointer_switch_marks_interrupted_without_replay(self):
        stale = Installation(
            id=str(uuid4()),
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="capability_verification",
            candidate_environment_id=None,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ),
            patch(
                "memora.application.engine_preflight.EnginePreflightService.preflight_candidate",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ),
        ):
            await service.recover()
        job = service.current
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.interrupted_stage, "capability_verification")
        self.assertEqual(job.stage, "interrupted")
        self.assertFalse(job.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_restart_after_pointer_switch_restores_old_runtime_from_record(self):
        candidate = self._candidate("1.1.0")
        job_id = str(uuid4())
        point = await engine_recovery.create_recovery_point(self.root, job_id=job_id)
        await asyncio.to_thread(
            environments.write_pointer,
            self.root,
            environments.new_pointer(candidate.environment_id, candidate.version),
        )
        self.note.write_text("# 新版本改写\n", encoding="utf-8")
        stale = Installation(
            id=job_id,
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="business_verification",
            pointer_switched=True,
            maintenance=True,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(return_value={"engines": 0}),
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ),
        ):
            await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.interrupted_stage, "business_verification")
        self.assertEqual(job.recovery.status, "restored")
        self.assertFalse(job.pointer_switched)
        self.assertFalse(manager.switch_maintenance_active())
        selection = environments.active_environment(self.root)
        self.assertTrue(selection.legacy)
        self.assertIn("原始内容", self.note.read_text(encoding="utf-8"))
        self.assertFalse(candidate.root.exists())
        self.assertFalse(point.directory.exists())

    async def test_restart_after_switch_without_recovery_blocks_maintenance(self):
        candidate = self._candidate("1.1.0")
        await asyncio.to_thread(
            environments.write_pointer,
            self.root,
            environments.new_pointer(candidate.environment_id, candidate.version),
        )
        stale = Installation(
            id=str(uuid4()),
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="business_verification",
            pointer_switched=True,
            maintenance=True,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "maintenance_blocked")
        self.assertTrue(job.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(job.recovery.status, "failed")
        self.assertIn("维护阻断", job.recovery.guidance or "")

    async def test_restart_with_foreign_pointer_preserves_site_and_point(self):
        candidate = self._candidate("1.1.0")
        job_id = str(uuid4())
        point = await engine_recovery.create_recovery_point(self.root, job_id=job_id)
        await engine_recovery.verify_recovery_point(point)
        stale = Installation(
            id=job_id,
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="switch",
            maintenance=True,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        high = environments.new_bundled_pointer("1.2.0").model_dump_json()
        self.layout.pointer_file.write_text(high, encoding="utf-8")
        note_before = self.note.read_bytes()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(side_effect=AssertionError("restore ran")),
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ),
        ):
            await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "maintenance_blocked")
        self.assertEqual(job.stage, "maintenance_blocked")
        self.assertTrue(job.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        self.assertEqual(job.recovery.status, "blocked")
        self.assertIn("维护阻断", job.recovery.guidance or "")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), high)
        self.assertTrue(point.directory.is_dir())
        self.assertTrue(candidate.root.exists())
        self.assertEqual(self.note.read_bytes(), note_before)

    async def test_restart_with_old_pointer_and_foreign_change_preserves_site(self):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        old_bytes = self.layout.pointer_file.read_bytes()
        candidate = self._candidate("1.1.0")
        job_id = str(uuid4())
        point = await engine_recovery.create_recovery_point(self.root, job_id=job_id)
        await engine_recovery.verify_recovery_point(point)
        stale = Installation(
            id=job_id,
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="switch",
            maintenance=True,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        high = environments.new_bundled_pointer("1.2.0").model_dump_json()
        self.layout.pointer_file.write_text(high, encoding="utf-8")
        note_before = self.note.read_bytes()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with patch.object(
            engine_switch,
            "verify_restored_runtime",
            new=AsyncMock(side_effect=AssertionError("restore ran")),
        ):
            await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "maintenance_blocked")
        self.assertTrue(job.maintenance)
        self.assertEqual(job.recovery.status, "blocked")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), high)
        self.assertNotEqual(self.layout.pointer_file.read_bytes(), old_bytes)
        self.assertTrue(point.directory.is_dir())
        self.assertTrue(candidate.root.exists())
        self.assertEqual(self.note.read_bytes(), note_before)

    async def test_restart_after_pointer_write_before_snapshot_restores_old_data(
        self,
    ):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        old_bytes = self.layout.pointer_file.read_bytes()
        candidate = self._candidate("1.1.0")
        job_id = str(uuid4())
        point = await engine_recovery.create_recovery_point(self.root, job_id=job_id)
        await asyncio.to_thread(
            environments.write_pointer,
            self.root,
            environments.new_pointer(candidate.environment_id, candidate.version),
        )
        note_before = self.note.read_bytes()
        self.note.write_text("# 新版本改写\n", encoding="utf-8")
        stale = Installation(
            id=job_id,
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="switch",
            pointer_switched=False,
            maintenance=True,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with (
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(return_value={"engines": 0}),
            ),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ),
        ):
            await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        self.assertEqual(job.recovery.status, "restored")
        self.assertFalse(job.pointer_switched)
        self.assertFalse(job.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), old_bytes)
        self.assertEqual(self.note.read_bytes(), note_before)
        self.assertFalse(candidate.root.exists())
        self.assertFalse(point.directory.exists())

    async def _run_interrupted_upgrade(self, damage: str):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, old.version)
        )
        old_pointer = self.layout.pointer_file.read_bytes()
        original = self.note.read_bytes()
        c = self._candidate("1.1.0")
        job = Installation(action="upgrade", target="1.1.0")

        async def persist():
            self.service._write(job)

        async def power_loss(*args, **kwargs):
            self.note.write_bytes(b"post-switch")
            raise asyncio.CancelledError

        with (
            self._run_patches(c, verify_business=power_loss),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            self.assertRaises(asyncio.CancelledError),
        ):
            await engine_switch.execute_switch(
                self.root,
                job,
                progress=lambda *a: None,
                on_stage=lambda *a: None,
                persist=persist,
            )
        saved = Installation.model_validate_json(self.service._path.read_bytes())
        self.assertEqual(
            (
                saved.status,
                saved.stage,
                saved.recovery.status,
                saved.pointer_switched,
                saved.previous_version,
                saved.candidate_environment_id,
            ),
            (
                "running",
                "business_verification",
                "verified",
                True,
                "1.0.0",
                c.environment_id,
            ),
        )
        self.assertTrue(saved.recovery_required)
        self.assertTrue(saved.previous_pointer_present)
        self.assertIsNotNone(saved.publish_pointer_sha256)
        before = self.layout.pointer_file.read_bytes()
        point = engine_recovery.load_recovery_point(self.root, saved.id)
        assert point is not None
        await engine_recovery.verify_recovery_point(point)
        if damage == "missing":
            point.directory.rename(point.directory.with_name("held"))
        elif damage == "corrupt":
            (point.directory / engine_recovery.RECOVERY_METADATA).write_bytes(b"{")
        manager.leave_switch_maintenance()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with patch.object(
            engine_switch,
            "verify_restored_runtime",
            new=AsyncMock(return_value={"engines": 0}),
        ):
            await service.recover()
        job_after = service.current
        assert job_after is not None
        if damage == "intact":
            self.assertEqual(
                (job_after.status, job_after.recovery.status),
                ("interrupted", "restored"),
            )
            self.assertEqual(self.layout.pointer_file.read_bytes(), old_pointer)
            self.assertEqual(self.note.read_bytes(), original)
            self.assertFalse(c.root.exists())
            self.assertFalse(point.directory.exists())
            self.assertFalse(manager.switch_maintenance_active())
            return
        self.assertEqual(job_after.status, "maintenance_blocked")
        self.assertTrue(job_after.maintenance and manager.switch_maintenance_active())
        self.assertIn(job_after.recovery.status, {"blocked", "failed"})
        self.assertEqual(self.layout.pointer_file.read_bytes(), before)
        self.assertTrue(c.python.is_file())
        self.assertEqual(self.note.read_bytes(), b"post-switch")
        self.assertIsNone(await service.ensure_pinned_engine())
        if damage == "missing":
            self.assertTrue((self.root / "engine-recovery" / "held").is_dir())
        else:
            self.assertTrue(point.directory.is_dir())
        snapshot_before = service._path.read_bytes()
        second = InstallationService(self.root)
        self.addAsyncCleanup(second.close)
        await second.recover()
        self.assertEqual(second.current.status, "maintenance_blocked")
        self.assertTrue(manager.switch_maintenance_active())
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("MEMORA_", "BMP_"))
        }
        env.update(
            MEMORA_AUTO_SYNC_ENGINE="1",
            MEMORA_ENGINE_RETRY_JOB_ID=saved.id,
        )
        with patch.dict(os.environ, env, clear=True):
            self.assertIsNone(await second.ensure_pinned_engine())
        with (
            patch.object(engine_switch, "execute_switch", new=AsyncMock()) as execute,
            self.assertRaises((InstallationBusy, InstallationStateInvalid)),
        ):
            await second.start("upgrade", "1.1.0")
        execute.assert_not_awaited()
        self.assertEqual(second._path.read_bytes(), snapshot_before)
        self.assertTrue(c.python.is_file())
        self.assertEqual(self.layout.pointer_file.read_bytes(), before)

    async def test_restart_intact_recovery_point_restores_upgrade(self):
        await self._run_interrupted_upgrade("intact")

    async def test_restart_missing_recovery_point_blocks_upgrade(self):
        await self._run_interrupted_upgrade("missing")

    async def test_restart_corrupt_recovery_point_blocks_upgrade(self):
        await self._run_interrupted_upgrade("corrupt")

    async def test_restart_legacy_upgrade_without_recovery_evidence_blocks(self):
        candidate = self._candidate("1.1.0")
        environments.write_pointer(
            self.root,
            environments.new_pointer(candidate.environment_id, candidate.version),
        )
        before = self.layout.pointer_file.read_bytes()
        note_before = self.note.read_bytes()
        stale = Installation(
            id=str(uuid4()),
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="switch",
            pointer_switched=True,
            maintenance=True,
            previous_version="1.0.0",
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "maintenance_blocked")
        self.assertTrue(job.maintenance and manager.switch_maintenance_active())
        self.assertIn(job.recovery.status, {"blocked", "failed"})
        self.assertEqual(self.layout.pointer_file.read_bytes(), before)
        self.assertTrue(candidate.root.exists())
        self.assertEqual(self.note.read_bytes(), note_before)
        self.assertIsNone(await service.ensure_pinned_engine())

    async def test_restart_after_success_persisted_before_cleanup_keeps_new_state(
        self,
    ):
        old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root, environments.new_pointer(old.environment_id, "1.0.0")
        )
        candidate = self._candidate("1.1.0")
        job_id = str(uuid4())
        point = await engine_recovery.create_recovery_point(self.root, job_id=job_id)
        await engine_recovery.verify_recovery_point(point)
        pointer = environments.new_pointer(candidate.environment_id, candidate.version)
        await asyncio.to_thread(environments.write_pointer, self.root, pointer)
        pointer_bytes = self.layout.pointer_file.read_bytes()
        self.note.write_bytes(b"post-switch")
        stale = Installation(
            id=job_id,
            action="upgrade",
            target="1.1.0",
            status="succeeded",
            stage="completed",
            version="1.1.0",
            pointer_switched=True,
            maintenance=False,
            candidate_environment_id=candidate.environment_id,
            candidate_version=candidate.version,
            recovery_required=True,
            previous_pointer_present=True,
            publish_pointer_sha256=hashlib.sha256(
                environments.serialize_pointer(pointer)
            ).hexdigest(),
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        await service.recover()
        job = service.current
        assert job is not None
        self.assertEqual(job.status, "succeeded")
        self.assertFalse(job.maintenance)
        self.assertFalse(manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), pointer_bytes)
        self.assertEqual(self.note.read_bytes(), b"post-switch")
        self.assertTrue(candidate.root.exists())
        self.assertFalse(point.directory.exists())
        with patch.object(
            engine_switch,
            "execute_switch",
            new=AsyncMock(side_effect=AssertionError("restart synced")),
        ):
            self.assertIsNone(await service.ensure_pinned_engine())


class PgProofPrecheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def _root(self, label: str) -> Path:
        root = self.base / label
        root.mkdir()
        RuntimeEnvironments.for_root(root).ensure_environments_root()
        return root

    async def test_engine_or_deployment_drift_never_reaches_database_probe(self):
        cases = (
            "engine_host",
            "engine_user",
            "engine_password",
            "engine_database",
            "engine_backend",
            "engine_unparseable",
            "deployment_target",
            "deployment_unparseable",
            "deployment_missing",
            "shared_config_missing",
        )
        for case in cases:
            with self.subTest(case=case):
                root = self._root(case)
                journal = await _write_shared_pg_layout(root, proof=True)
                before = journal.read_bytes()
                shared = SharedEngineStorage.for_root(root)
                deployment_file = root / "deployment.json"
                if case.startswith("engine_"):
                    payload = json.loads(shared.config_file.read_text(encoding="utf-8"))
                    if case == "engine_unparseable":
                        payload["database_url"] = "invalid"
                    else:
                        url = make_url(payload["database_url"])
                        if case == "engine_host":
                            url = url.set(host="db.other")
                        elif case == "engine_user":
                            url = url.set(username="other")
                        elif case == "engine_password":
                            url = url.set(password="other-secret")
                        elif case == "engine_database":
                            url = url.set(database="other_db")
                        else:
                            payload["database_backend"] = "sqlite"
                        if case != "engine_backend":
                            payload["database_url"] = url.render_as_string(
                                hide_password=False
                            )
                    shared.config_file.write_text(json.dumps(payload), encoding="utf-8")
                elif case == "deployment_target":
                    payload = json.loads(deployment_file.read_text(encoding="utf-8"))
                    url = make_url(payload["database_url"])
                    payload["database_url"] = url.set(host="db.other").render_as_string(
                        hide_password=False
                    )
                    deployment_file.write_text(json.dumps(payload), encoding="utf-8")
                elif case == "deployment_unparseable":
                    payload = json.loads(deployment_file.read_text(encoding="utf-8"))
                    payload["database_url"] = "invalid"
                    deployment_file.write_text(json.dumps(payload), encoding="utf-8")
                elif case == "deployment_missing":
                    deployment_file.unlink()
                else:
                    shared.config_file.unlink()
                with patch.object(
                    environments,
                    "_verify_first_install_database",
                    return_value=True,
                ) as verify:
                    self.assertFalse(environments.first_install_proof(root), case)
                    self.assertTrue(
                        engine_switch.switch_requires_recovery_point(
                            root, [shared], None
                        ),
                        case,
                    )
                    verify.assert_not_called()
                self.assertEqual(journal.read_bytes(), before)


@unittest.skipUnless(
    os.getenv("MEMORA_TEST_SETUP_POSTGRES_URL"),
    "Requires disposable PostgreSQL cluster with CREATEDB",
)
class PostgresFirstInstallVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_database_binds_oid_owner_and_empty_state(self):
        url = make_url(os.environ["MEMORA_TEST_SETUP_POSTGRES_URL"])
        name = "memora_probe_" + uuid4().hex
        admin = await asyncpg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            database=url.database,
            timeout=5,
        )
        engine_url = url.set(database=name)
        try:
            await admin.execute(f'CREATE DATABASE "{name}"')
            oid = int(
                await admin.fetchval(
                    "SELECT oid FROM pg_database WHERE datname = $1", name
                )
            )
            self.assertTrue(
                await environments._verify_first_install_database_async(
                    url, engine_url, oid
                )
            )
            engine = await asyncpg.connect(
                host=url.host,
                port=url.port,
                user=url.username,
                password=url.password,
                database=name,
                timeout=5,
            )
            try:
                await engine.execute("CREATE TABLE existing_data (n integer)")
            finally:
                await engine.close()
            self.assertFalse(
                await environments._verify_first_install_database_async(
                    url, engine_url, oid
                )
            )
            await admin.execute(f'DROP DATABASE "{name}"')
            await admin.execute(f'CREATE DATABASE "{name}"')
            new_oid = int(
                await admin.fetchval(
                    "SELECT oid FROM pg_database WHERE datname = $1", name
                )
            )
            self.assertNotEqual(new_oid, oid)
            self.assertFalse(
                await environments._verify_first_install_database_async(
                    url, engine_url, oid
                )
            )
            self.assertTrue(
                await environments._verify_first_install_database_async(
                    url, engine_url, new_oid
                )
            )
        finally:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
            await admin.close()


_REAL_VERIFY_RESTORED_RUNTIME = engine_switch.verify_restored_runtime


class ShutdownAndPostCommitTests(SwitchBase):
    """Formal regressions for S1.4 shutdown races, post-commit cleanup and attribution."""

    def setUp(self):
        super().setUp()
        self.old = self._candidate("1.0.0")
        environments.write_pointer(
            self.root,
            environments.new_pointer(self.old.environment_id, self.old.version),
        )
        self.old_bytes = self.layout.pointer_file.read_bytes()
        self.original_note = self.note.read_bytes()
        self.new = self._candidate()
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)
        self.enterContext(
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=self.new),
            )
        )
        self.enterContext(
            patch.object(engine_switch, "_verify_import", new=AsyncMock())
        )
        self.enterContext(
            patch.object(
                engine_switch,
                "verify_restored_runtime",
                new=AsyncMock(return_value={"engines": 1}),
            )
        )
        self.enterContext(
            patch.object(
                engine_switch.manager,
                "ensure_api_server",
                new=AsyncMock(
                    return_value={"running": True, "url": "http://127.0.0.1:1"}
                ),
            )
        )
        self.registry = self.enterContext(
            patch.object(
                engine_switch,
                "_check_engine_registry",
                new=AsyncMock(side_effect=self._mark_verified),
            )
        )

    async def _mark_verified(self, _url: str) -> None:
        self.note.write_bytes(b"verified-update")

    def _snapshot(self) -> Installation:
        return Installation.model_validate_json(self.service._path.read_bytes())

    async def _reboot(self) -> InstallationService:
        manager.leave_switch_maintenance()
        restarted = InstallationService(self.root)
        self.addAsyncCleanup(restarted.close)
        await restarted.recover()
        return restarted

    async def test_close_waits_for_pointer_writer_and_preserves_candidate(self):
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        release = threading.Event()
        done = threading.Event()
        actual_replace = Path.replace

        def gated_replace(path: Path, target: Path):
            if target != self.layout.pointer_file:
                return actual_replace(path, target)
            loop.call_soon_threadsafe(ready.set)
            try:
                if not release.wait(20):
                    raise RuntimeError("rendezvous timed out")
                return actual_replace(path, target)
            finally:
                done.set()

        with patch.object(Path, "replace", new=gated_replace):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(ready.wait(), 20)
            closer = asyncio.create_task(self.service.close())
            try:
                await asyncio.sleep(0.1)
                self.assertFalse(closer.done())
                self.assertTrue(self.new.python.is_file())
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(done.wait, 10))
            await asyncio.wait_for(closer, 20)

        await self._reboot()
        snap = self._snapshot()
        self.assertEqual(snap.status, "interrupted")
        self.assertEqual(snap.recovery.status, "restored")
        self.assertFalse(manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), self.old_bytes)
        self.assertEqual(self.note.read_bytes(), self.original_note)

    async def test_close_after_atomic_replace_before_return_recovers_cleanly(self):
        real_write = environments.write_pointer
        loop = asyncio.get_running_loop()
        replaced = asyncio.Event()
        release = threading.Event()
        done = threading.Event()

        def paused_write(*args, **kwargs):
            real_write(*args, **kwargs)
            loop.call_soon_threadsafe(replaced.set)
            try:
                if not release.wait(20):
                    raise RuntimeError("rendezvous timed out")
            finally:
                done.set()

        with patch.object(environments, "write_pointer", side_effect=paused_write):
            await self.service.start("upgrade", "1.1.0")
            try:
                await asyncio.wait_for(replaced.wait(), 20)
                closer = asyncio.create_task(self.service.close())
                await asyncio.sleep(0)
            finally:
                release.set()
            await asyncio.wait_for(closer, 20)
            self.assertTrue(await asyncio.to_thread(done.wait, 10))

        during = self._snapshot()
        self.assertEqual(during.status, "running")
        self.assertTrue(during.maintenance)
        self.assertTrue(manager.switch_maintenance_active())
        await self._reboot()
        after = self._snapshot()
        self.assertEqual(after.status, "interrupted")
        self.assertEqual(after.recovery.status, "restored")
        self.assertFalse(manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), self.old_bytes)

    async def test_cleanup_cancel_and_errors_do_not_rewrite_committed_success(self):
        started = asyncio.Event()
        proceed = asyncio.Event()
        actual_discard = engine_recovery.discard_recovery_point_async

        async def hold(point):
            started.set()
            await proceed.wait()
            await actual_discard(point)

        with patch.object(
            engine_recovery, "discard_recovery_point_async", side_effect=hold
        ):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(started.wait(), 20)
            self.assertEqual(self._snapshot().status, "succeeded")
            closer = asyncio.create_task(self.service.close())
            await asyncio.sleep(0)
            proceed.set()
            await asyncio.wait_for(closer, 20)

        self.assertEqual(self._snapshot().status, "succeeded")
        self.assertFalse(manager.switch_maintenance_active())
        await self._reboot()
        self.assertEqual(self._snapshot().status, "succeeded")
        self.assertIsNone(
            engine_recovery.load_recovery_point(self.root, self._snapshot().id)
        )

    async def test_cleanup_exception_and_parent_rmdir_do_not_rollback_success(self):
        actual_rmdir = Path.rmdir
        seen: list[str] = []

        def denied_parent(path: Path, *args, **kwargs):
            if path == self.root / "engine-recovery":
                seen.append(self._snapshot().status)
                raise PermissionError("busy")
            return actual_rmdir(path, *args, **kwargs)

        with patch.object(Path, "rmdir", new=denied_parent):
            await self.service.start("upgrade", "1.1.0")
            assert self.service._task is not None
            await asyncio.wait_for(self.service._task, 20)

        self.assertEqual(seen, ["succeeded"])
        self.assertEqual(self._snapshot().status, "succeeded")
        self.assertEqual(self.note.read_bytes(), b"verified-update")
        self.assertFalse(manager.switch_maintenance_active())

    async def test_pointer_change_during_final_registry_check_blocks(self):
        foreign = self._candidate("1.2.0")
        expected: list[bytes] = []

        async def hijack(_url: str) -> None:
            environments.write_pointer(
                self.root,
                environments.new_pointer(foreign.environment_id, foreign.version),
            )
            expected.append(self.layout.pointer_file.read_bytes())
            self.note.write_bytes(b"external")

        self.registry.side_effect = hijack
        await self.service.start("upgrade", "1.1.0")
        assert self.service._task is not None
        await asyncio.wait_for(self.service._task, 20)
        snap = self._snapshot()
        self.assertEqual(snap.status, "maintenance_blocked")
        self.assertTrue(snap.maintenance and manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), expected[0])
        self.assertEqual(self.note.read_bytes(), b"external")
        self.assertIsNotNone(engine_recovery.load_recovery_point(self.root, snap.id))

    async def test_restored_pointer_change_during_final_registry_check_blocks(self):
        foreign = self._candidate("1.2.0")
        expected: list[bytes] = []

        async def hijack_old(_url: str) -> None:
            if (
                environments.read_pointer(self.root).environment_id
                == self.new.environment_id
            ):
                raise engine_switch.EngineSwitchError("business_verification_failed")
            environments.write_pointer(
                self.root,
                environments.new_pointer(foreign.environment_id, foreign.version),
            )
            expected.append(self.layout.pointer_file.read_bytes())
            self.note.write_bytes(b"external")

        self.registry.side_effect = hijack_old
        with patch.object(
            engine_switch,
            "verify_restored_runtime",
            new=_REAL_VERIFY_RESTORED_RUNTIME,
        ):
            await self.service.start("upgrade", "1.1.0")
            assert self.service._task is not None
            await asyncio.wait_for(self.service._task, 20)
        snap = self._snapshot()
        self.assertEqual(snap.status, "maintenance_blocked")
        self.assertTrue(snap.maintenance and manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), expected[0])
        self.assertIsNotNone(engine_recovery.load_recovery_point(self.root, snap.id))

    async def test_restart_keeps_recovery_evidence_when_terminal_write_fails(self):
        job = Installation(action="upgrade", target="1.1.0")

        async def persist() -> bool:
            self.service._write(job)
            return True

        async def crash(_url: str) -> None:
            self.note.write_bytes(b"unverified")
            raise asyncio.CancelledError

        self.registry.side_effect = crash
        with self.assertRaises(asyncio.CancelledError):
            await engine_switch.execute_switch(
                self.root,
                job,
                progress=lambda *_: None,
                on_stage=lambda *_: None,
                persist=persist,
            )
        manager.leave_switch_maintenance()
        restarted = InstallationService(self.root)
        self.addAsyncCleanup(restarted.close)
        with patch.object(restarted, "_write", side_effect=OSError("disk full")):
            await restarted.recover()
        self.assertIsNotNone(engine_recovery.load_recovery_point(self.root, job.id))
        self.assertTrue(self.new.python.is_file())
        self.assertTrue(manager.switch_maintenance_active())

    async def test_early_interruption_before_backup_with_proof_is_interrupted(self):
        job = Installation(action="upgrade", target="1.1.0")

        async def persist() -> bool:
            self.service._write(job)
            return True

        with (
            patch.object(
                engine_switch,
                "_verify_import",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            await engine_switch.execute_switch(
                self.root,
                job,
                progress=lambda *_: None,
                on_stage=lambda *_: None,
                persist=persist,
            )
        await self._reboot()
        snap = self._snapshot()
        self.assertEqual(snap.status, "interrupted")
        self.assertFalse(manager.switch_maintenance_active())
        self.assertEqual(self.layout.pointer_file.read_bytes(), self.old_bytes)
        self.assertFalse(self.new.python.exists())

    async def test_early_interruption_without_initial_proof_stays_blocked(self):
        job = Installation(
            action="upgrade",
            target="1.1.0",
            stage="capability_verification",
            previous_version="1.0.0",
            candidate_version="1.1.0",
            candidate_environment_id=self.new.environment_id,
        )
        self.service._write(job)
        await self._reboot()
        snap = self._snapshot()
        self.assertEqual(snap.status, "maintenance_blocked")
        self.assertTrue(snap.maintenance and manager.switch_maintenance_active())
        self.assertTrue(self.new.python.is_file())

    async def test_interrupted_with_publish_evidence_activates_maintenance(self):
        job = Installation(
            action="upgrade",
            target="1.1.0",
            status="interrupted",
            stage="interrupted",
            previous_version="1.0.0",
            candidate_version="1.1.0",
            candidate_environment_id=self.new.environment_id,
            publish_pointer_sha256="0" * 64,
        )
        job.recovery.status = "verified"
        self.service._write(job)
        restarted = await self._reboot()
        self.assertTrue(manager.switch_maintenance_active())
        self.assertTrue(restarted._unresolved_state)

    async def _assert_close_waits_for_terminal_write(self, *, fail: bool) -> None:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        completed = threading.Event()
        actual_replace = Path.replace

        def gated_replace(path: Path, target: Path):
            if target != self.service._path or not path.is_file():
                return actual_replace(path, target)
            if (
                Installation.model_validate_json(path.read_bytes()).status
                != "succeeded"
            ):
                return actual_replace(path, target)
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(20):
                    raise TimeoutError("rendezvous timed out")
                if fail:
                    raise OSError("terminal replace failed")
                return actual_replace(path, target)
            finally:
                completed.set()

        with patch.object(Path, "replace", new=gated_replace):
            await self.service.start("upgrade", "1.1.0")
            closer = None
            try:
                await asyncio.wait_for(entered.wait(), 20)
                self.assertEqual(self._snapshot().status, "running")
                visible = self.service.job_snapshot()
                assert visible is not None
                self.assertEqual(visible.status, "running")
                closer = asyncio.create_task(self.service.close())
                await asyncio.sleep(0.1)
                self.assertFalse(closer.done())
                self.assertTrue(manager.switch_maintenance_active())
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(completed.wait, 10))
            assert closer is not None
            await asyncio.wait_for(closer, 20)

        restarted = await self._reboot()
        assert restarted.current is not None
        if fail:
            self.assertEqual(restarted.current.status, "maintenance_blocked")
            self.assertTrue(manager.switch_maintenance_active())
        else:
            self.assertEqual(restarted.current.status, "succeeded")
            self.assertFalse(manager.switch_maintenance_active())

    async def test_close_waits_for_terminal_snapshot_write_success(self):
        await self._assert_close_waits_for_terminal_write(fail=False)

    async def test_close_waits_for_terminal_snapshot_write_failure(self):
        await self._assert_close_waits_for_terminal_write(fail=True)

    async def test_close_waits_for_rollback_pointer_restore_worker(self):
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        completed = threading.Event()
        actual_replace = Path.replace

        def gated_replace(path: Path, target: Path):
            if (
                target != self.layout.pointer_file
                or path.read_bytes() != self.old_bytes
            ):
                return actual_replace(path, target)
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(20):
                    raise TimeoutError("rendezvous timed out")
                return actual_replace(path, target)
            finally:
                completed.set()

        self.registry.side_effect = engine_switch.EngineSwitchError(
            "business_verification_failed"
        )
        with patch.object(Path, "replace", new=gated_replace):
            await self.service.start("upgrade", "1.1.0")
            try:
                await asyncio.wait_for(entered.wait(), 20)
                closer = asyncio.create_task(self.service.close())
                await asyncio.sleep(0.1)
                self.assertFalse(closer.done())
                self.assertEqual(
                    environments.read_pointer(self.root).version, self.new.version
                )
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(completed.wait, 10))
            await asyncio.wait_for(closer, 20)

        restarted = await self._reboot()
        assert restarted.current is not None
        self.assertEqual(restarted.current.status, "rolled_back")
        self.assertEqual(self.layout.pointer_file.read_bytes(), self.old_bytes)
        self.assertFalse(manager.switch_maintenance_active())


@unittest.skipUnless(os.name == "nt", "requires Windows sharing semantics")
class WindowsSidecarRecoveryTests(SwitchBase):
    async def test_transient_wal_sharing_violation_recovers_within_bound(self):
        candidate = self._candidate("1.1.0")
        before = self.note.read_bytes()
        path = self.storage.database
        held: list[sqlite3.Connection] = []
        timers: list[threading.Timer] = []
        attempts: list[str] = []
        original_unlink = Path.unlink

        def release() -> None:
            if held:
                held.pop().close()

        def unlink(target: Path, *args, **kwargs):
            if target.parent == path.parent and target.name in (
                "memory.db-wal",
                "memory.db-shm",
                "memory.db-journal",
            ):
                attempts.append(target.name)
            return original_unlink(target, *args, **kwargs)

        async def failure(root, storages, *, environment_id, version):
            self.note.write_bytes(b"switched marker")
            db = sqlite3.connect(path, check_same_thread=False)
            held.append(db)
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("UPDATE project SET path='changed'")
            db.commit()
            self.assertTrue(path.with_name("memory.db-wal").is_file())
            timer = threading.Timer(0.35, release)
            timers.append(timer)
            timer.start()
            raise engine_switch.EngineSwitchError("business_verification_failed")

        try:
            with (
                self._run_patches(candidate, verify_business=failure),
                patch.object(Path, "unlink", unlink),
            ):
                await self.service.start("upgrade", "1.1.0")
                result = await self._finish(self.service)
            self.assertEqual(result.status, "rolled_back")
            self.assertEqual(result.recovery.status, "restored")
            self.assertFalse(result.maintenance)
            self.assertFalse(self.layout.pointer_file.exists())
            self.assertEqual(self.note.read_bytes(), before)
            self.assertGreater(len(attempts), 1)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                self.assertEqual(
                    db.execute("SELECT path FROM project").fetchone()[0],
                    str(self.project),
                )
        finally:
            for timer in timers:
                timer.cancel()
                timer.join()
            release()

    async def test_persistent_wal_lock_blocks_and_preserves_site(self):
        candidate = self._candidate("1.1.0")
        path = self.storage.database
        held: list[sqlite3.Connection] = []

        async def failure(root, storages, *, environment_id, version):
            self.note.write_bytes(b"switched marker")
            db = sqlite3.connect(path, check_same_thread=False)
            held.append(db)
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("UPDATE project SET path='changed'")
            db.commit()
            raise engine_switch.EngineSwitchError("business_verification_failed")

        try:
            with self._run_patches(candidate, verify_business=failure):
                await self.service.start("upgrade", "1.1.0")
                result = await self._finish(self.service)
            self.assertEqual(result.status, "maintenance_blocked")
            self.assertEqual(result.recovery.status, "failed")
            self.assertTrue(result.maintenance)
            self.assertTrue(manager.switch_maintenance_active())
            self.assertTrue(self.layout.pointer_file.is_file())
            self.assertTrue(candidate.root.is_dir())
            self.assertTrue(
                (self.root / "engine-recovery" / result.id / "recovery.json").is_file()
            )
            self.assertEqual(self.note.read_bytes(), b"switched marker")
        finally:
            while held:
                held.pop().close()

    def test_sidecar_unlink_does_not_retry_access_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            side = Path(tmp) / "memory.db-wal"
            side.write_bytes(b"data")
            denied = PermissionError("access denied")
            denied.winerror = 5
            calls = 0

            def fail_unlink(target: Path, *args, **kwargs):
                nonlocal calls
                calls += 1
                raise denied

            with (
                patch.object(Path, "unlink", fail_unlink),
                self.assertRaises(PermissionError),
            ):
                engine_recovery._unlink_sidecar(side)
            self.assertEqual(calls, 1)

    def test_sidecar_unlink_aborts_when_guard_detects_foreign_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            side = Path(tmp) / "memory.db-wal"
            side.write_bytes(b"data")
            sharing = PermissionError("sharing violation")
            sharing.winerror = 32
            guard_calls = 0

            def guard() -> None:
                nonlocal guard_calls
                guard_calls += 1
                if guard_calls >= 2:
                    raise engine_recovery.RecoveryRestoreFailed("recovery_conflict")

            def fail_unlink(target: Path, *args, **kwargs):
                raise sharing

            with (
                patch.object(Path, "unlink", fail_unlink),
                self.assertRaises(engine_recovery.RecoveryRestoreFailed) as caught,
            ):
                engine_recovery._unlink_sidecar(side, guard=guard)
            self.assertEqual(caught.exception.code, "recovery_conflict")
            self.assertGreaterEqual(guard_calls, 2)


class StopLifecycleRegressionTests(SwitchBase):
    class _RefusesStop:
        pid = None
        returncode = None

        def __init__(self) -> None:
            self.calls = 0

        def terminate(self) -> None:
            self.calls += 1
            raise PermissionError("controlled stop failure")

        kill = terminate

    class _Stoppable:
        pid = None
        returncode = None

        def __init__(self) -> None:
            self.calls = 0

        def terminate(self) -> None:
            self.calls += 1
            self.returncode = 0

        kill = terminate

        async def wait(self) -> int:
            assert self.returncode is not None
            return self.returncode

    async def test_stop_failure_before_publish_preserves_pointer_and_tracking(self):
        candidate = self._candidate("1.1.0")
        proc = self._RefusesStop()
        key = self.storage.engine_start_dir
        manager._api_processes[key] = proc  # type: ignore[assignment]
        manager._ports[key] = 62000
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)
        self.addCleanup(manager._runtime()._stop_pending.pop, key, None)

        with self._run_patches(candidate):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)

        self.assertGreaterEqual(proc.calls, 1)
        self.assertNotEqual(result.status, "succeeded")
        self.assertFalse(self.layout.pointer_file.exists())
        self.assertIs(manager._api_processes.get(key), proc)

    async def test_stop_failure_before_restore_blocks_without_overwriting_data(self):
        candidate = self._candidate("1.1.0")
        proc = self._RefusesStop()
        key = self.storage.engine_start_dir
        marker = b"candidate content before rejected stop"
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)
        self.addCleanup(manager._runtime()._stop_pending.pop, key, None)

        async def verify(root, storages, *, environment_id, version):
            manager._api_processes[key] = proc  # type: ignore[assignment]
            manager._ports[key] = 62000
            self.note.write_bytes(marker)
            raise engine_switch.EngineSwitchError("business_verification_failed")

        with (
            self._run_patches(candidate, verify_business=verify),
            patch.object(
                engine_recovery,
                "restore_recovery_point",
                wraps=engine_recovery.restore_recovery_point,
            ) as restore,
        ):
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)

        self.assertGreaterEqual(proc.calls, 1)
        self.assertEqual(restore.await_count, 0)
        self.assertEqual(self.note.read_bytes(), marker)
        self.assertTrue(self.layout.pointer_file.exists())
        self.assertTrue(candidate.root.is_dir())
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertTrue(manager.switch_maintenance_active())
        self.assertIs(manager._api_processes.get(key), proc)

    async def test_stop_workspace_apis_partial_failure_and_same_key_replacement(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            _StopUnconfirmed,
        )

        runtime = BasicMemoryRuntime(self.root)
        key_a = self.root / "engine-a"
        key_b = self.root / "engine-b"
        ok_proc = self._Stoppable()
        bad_proc = self._RefusesStop()
        runtime._api_processes[key_a] = ok_proc  # type: ignore[assignment]
        runtime._ports[key_a] = 50001
        runtime._api_processes[key_b] = bad_proc  # type: ignore[assignment]
        runtime._ports[key_b] = 50002

        with self.assertRaises(_StopUnconfirmed):
            await runtime.stop_workspace_apis()

        self.assertNotIn(key_a, runtime._api_processes)
        self.assertNotIn(key_a, runtime._ports)
        self.assertIs(runtime._api_processes.get(key_b), bad_proc)

        # Same-key replacement during terminate must keep the new process object.
        runtime._api_processes.clear()
        runtime._ports.clear()
        old_proc = self._Stoppable()
        replacement = self._Stoppable()

        class ReplacingProcess:
            pid = None
            returncode = None

            def terminate(self_inner) -> None:
                self_inner.returncode = 0
                runtime._api_processes[key_a] = replacement  # type: ignore[assignment]
                runtime._ports[key_a] = 50003

            kill = terminate

            async def wait(self_inner) -> int:
                return 0

        old_proc = ReplacingProcess()
        runtime._api_processes[key_a] = old_proc  # type: ignore[assignment]
        runtime._ports[key_a] = 50001
        with self.assertRaises(_StopUnconfirmed):
            await runtime.stop_workspace_apis()
        self.assertIs(runtime._api_processes.get(key_a), replacement)
        self.assertEqual(runtime._ports.get(key_a), 50003)

    @unittest.skipUnless(os.name == "nt", "Windows taskkill behavior")
    async def test_windows_taskkill_nonzero_and_timeout_reap_helper_and_fail(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            _StopUnconfirmed,
        )

        class Parent:
            pid = 0
            returncode = None

            def terminate(self) -> None:
                self.returncode = 1

            kill = terminate

            async def wait(self) -> int:
                self.returncode = 0
                return 0

        class Helper(Parent):
            def __init__(self, code: int | None) -> None:
                self.code = code
                self.waited = 0

            async def wait(self) -> int:
                self.waited += 1
                if self.code is None and self.returncode is None:
                    raise TimeoutError("synthetic helper timeout")
                if self.returncode is None:
                    self.returncode = self.code
                return self.returncode

        for code in (1, None):
            with self.subTest(code=code):
                runtime = BasicMemoryRuntime(self.root)
                helper = Helper(code)
                parent = Parent()
                runtime._api_processes[self.root] = parent  # type: ignore[assignment]
                with (
                    patch.object(
                        asyncio, "create_subprocess_exec", return_value=helper
                    ),
                    self.assertRaises(_StopUnconfirmed),
                ):
                    await runtime.stop_workspace_apis()
                if code is None:
                    self.assertIsNotNone(helper.returncode)
                    self.assertGreaterEqual(helper.waited, 2)

    def test_benign_taskkill_race_parser_is_strict(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            _is_benign_taskkill_race,
            _is_benign_taskkill_text,
        )

        self.assertTrue(
            _is_benign_taskkill_text(
                "错误: 无法终止 PID 100 (属于 PID 1 子进程)的进程。\n"
                "原因: 没有此任务的实例在运行。\n"
            )
        )
        self.assertTrue(
            _is_benign_taskkill_race(
                b"ERROR: The process with PID 100 could not be terminated.\n"
                b"Reason: There is no running instance of the task.\n"
            )
        )
        self.assertFalse(_is_benign_taskkill_race(b""))
        self.assertFalse(
            _is_benign_taskkill_race(
                b"ERROR: The process with PID 100 could not be terminated.\n"
                b"Reason: Access is denied.\n"
            )
        )
        self.assertFalse(
            _is_benign_taskkill_race(
                b"ERROR: The process with PID 100 could not be terminated.\n"
                b"Reason: There is no running instance of the task. Access is denied.\n"
            )
        )
        self.assertFalse(
            _is_benign_taskkill_race(
                b"ERROR: The process with PID 100 could not be terminated.\n"
                b"Reason: There is no running instance of the task.\n"
                b"ERROR: The process with PID 200 could not be terminated.\n"
                b"Reason: Access is denied.\n"
            )
        )


class FreshInstallStopLifecycleTests(unittest.IsolatedAsyncioTestCase):
    setUp = FreshInstallSwitchTests.setUp
    tearDown = FreshInstallSwitchTests.tearDown
    _candidate = FreshInstallSwitchTests._candidate
    _env = FreshInstallSwitchTests._env

    async def _run_fresh_case(self, proc, *, mutate_pointer: bool = False):
        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        key = storage.engine_start_dir
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)

        async def start_api(scope, root):
            manager._api_processes[key] = proc
            manager._ports[key] = 62001
            return {"running": True, "url": "http://127.0.0.1:62001"}

        original_stop = manager.stop_workspace_apis

        async def stop_with_optional_conflict():
            await original_stop()
            if mutate_pointer:
                self.layout.pointer_file.write_bytes(
                    environments.serialize_pointer(
                        environments.new_pointer(str(uuid4()), "1.9.9")
                    )
                )

        registry = AsyncMock(
            side_effect=engine_switch.EngineSwitchError("business_verification_failed")
        )
        try:
            with (
                self._env({}),
                patch.object(
                    engine_switch,
                    "install_candidate_for_switch",
                    new=AsyncMock(return_value=candidate),
                ),
                patch.object(engine_switch, "_verify_import", new=AsyncMock()),
                patch.object(manager, "ensure_api_server", new=start_api),
                patch.object(engine_switch, "_check_engine_registry", new=registry),
                patch.object(
                    manager,
                    "stop_workspace_apis",
                    side_effect=stop_with_optional_conflict,
                ),
            ):
                await service.start("install", "1.1.0")
                await asyncio.wait_for(service._task, 20)
                return service.current, candidate, key
        finally:
            manager._api_processes.pop(key, None)
            manager._ports.pop(key, None)
            manager._runtime()._stop_pending.pop(key, None)

    async def test_fresh_install_stops_candidate_after_registry_failure(self):
        proc = StopLifecycleRegressionTests._Stoppable()
        result, candidate, key = await self._run_fresh_case(proc)
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.maintenance)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.layout.pointer_file.exists())
        self.assertFalse(candidate.root.exists())
        self.assertNotIn(key, manager._api_processes)

    async def test_fresh_install_stop_failure_blocks_and_preserves_candidate(self):
        proc = StopLifecycleRegressionTests._RefusesStop()
        result, candidate, _ = await self._run_fresh_case(proc)
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertTrue(result.maintenance)
        self.assertTrue(self.layout.pointer_file.exists())
        self.assertTrue(candidate.root.exists())

    async def test_fresh_install_foreign_pointer_during_stop_blocks(self):
        proc = StopLifecycleRegressionTests._Stoppable()
        result, candidate, _ = await self._run_fresh_case(proc, mutate_pointer=True)
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertTrue(result.maintenance)
        self.assertEqual(result.recovery.status, "blocked")
        self.assertTrue(self.layout.pointer_file.exists())
        self.assertTrue(candidate.root.exists())

    async def test_first_install_shutdown_keeps_candidate_when_stop_fails(self):
        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        key = storage.engine_start_dir
        candidate = self._candidate()
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        runtime = manager._runtime()
        proc = StopLifecycleRegressionTests._RefusesStop()
        entered = asyncio.Event()
        for registry in (runtime._api_processes, runtime._ports, runtime._stop_pending):
            self.addCleanup(registry.pop, key, None)

        async def hold(*args, **kwargs):
            runtime._api_processes[key] = proc
            runtime._ports[key] = 62016
            entered.set()
            await asyncio.Event().wait()

        with (
            self._env({}),
            patch.object(
                engine_switch,
                "install_candidate_for_switch",
                new=AsyncMock(return_value=candidate),
            ),
            patch.object(engine_switch, "_verify_import", new=AsyncMock()),
            patch.object(engine_switch, "verify_business_runtime", new=hold),
        ):
            await service.start("install", "1.1.0")
            await asyncio.wait_for(entered.wait(), 20)
            pointer = self.layout.pointer_file.read_bytes()
            await asyncio.wait_for(service.close(), 20)
            await runtime.stop_all()
            self.assertGreater(proc.calls, 0)
            self.assertIsNone(proc.returncode)
            for registry in (
                runtime._api_processes,
                runtime._ports,
                runtime._stop_pending,
            ):
                registry.pop(key, None)
            manager.leave_switch_maintenance()
            restarted = InstallationService(self.root)
            self.addAsyncCleanup(restarted.close)
            await restarted.recover()
            self.assertEqual(restarted.current.status, "maintenance_blocked")
            self.assertTrue(manager.switch_maintenance_active())
            self.assertEqual(self.layout.pointer_file.read_bytes(), pointer)
            self.assertTrue(candidate.root.exists())


class ShutdownStopEvidenceTests(SwitchBase):
    async def _close_in_verification(
        self, *, refuse: bool, fail_write_once: bool = False
    ):
        candidate = self._candidate()
        original = self.note.read_bytes()
        entered = asyncio.Event()
        key = self.storage.engine_start_dir
        runtime = manager._runtime()
        proc = (
            StopLifecycleRegressionTests._RefusesStop()
            if refuse
            else StopLifecycleRegressionTests._Stoppable()
        )
        for registry in (runtime._api_processes, runtime._ports, runtime._stop_pending):
            self.addCleanup(registry.pop, key, None)

        async def hold(*args, **kwargs):
            runtime._api_processes[key] = proc
            runtime._ports[key] = 62015
            self.note.write_bytes(b"candidate in progress")
            entered.set()
            await asyncio.Event().wait()

        write = self.service._write
        injected = False

        def flaky_write(snapshot):
            nonlocal injected
            if (
                fail_write_once
                and not injected
                and snapshot.status == "maintenance_blocked"
            ):
                injected = True
                raise OSError("controlled terminal write failure")
            write(snapshot)

        with (
            self._run_patches(candidate, verify_business=hold),
            patch.object(self.service, "_write", side_effect=flaky_write),
            patch.object(
                engine_recovery,
                "restore_recovery_point",
                wraps=engine_recovery.restore_recovery_point,
            ) as restore,
        ):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(entered.wait(), 20)
            pointer = self.layout.pointer_file.read_bytes()
            await asyncio.wait_for(self.service.close(), 20)
            await runtime.stop_all()
            self.assertEqual(injected, fail_write_once)
            self.assertGreater(proc.calls, 0)
            disk = Installation.model_validate_json(self.service._path.read_bytes())
            self.assertEqual(
                disk.status, "maintenance_blocked" if refuse else "running"
            )
            if refuse:
                self.assertTrue(disk.maintenance)
                self.assertTrue(disk.pointer_switched)
                self.assertEqual(disk.recovery.status, "blocked")
                self.assertEqual(disk.failed_stage, "business_verification")
                self.assertIs(runtime._stop_pending.get(key), proc)
                self.assertIsNone(proc.returncode)
            else:
                self.assertIsNotNone(proc.returncode)
                self.assertNotIn(key, runtime._api_processes)

            # A new deployment does not inherit the first interpreter's registry.
            for registry in (
                runtime._api_processes,
                runtime._ports,
                runtime._stop_pending,
            ):
                registry.pop(key, None)
            for _ in range(2 if refuse else 1):
                manager.leave_switch_maintenance()
                restarted = InstallationService(self.root)
                self.addAsyncCleanup(restarted.close)
                await restarted.recover()
                self.assertEqual(manager.switch_maintenance_active(), refuse)
                if refuse:
                    self.assertEqual(restarted.current.status, "maintenance_blocked")
                    self.assertEqual(self.layout.pointer_file.read_bytes(), pointer)
                    self.assertTrue(candidate.root.exists())
                    self.assertIsNotNone(
                        engine_recovery.load_recovery_point(self.root, disk.id)
                    )
                    self.assertEqual(self.note.read_bytes(), b"candidate in progress")
                    restore.assert_not_awaited()
                    with patch.dict(
                        os.environ,
                        {
                            "MEMORA_AUTO_SYNC_ENGINE": "1",
                            "MEMORA_ENGINE_RETRY_JOB_ID": disk.id,
                        },
                    ):
                        self.assertIsNone(await restarted.ensure_pinned_engine())
                        self.assertEqual(restarted.current.id, disk.id)
                else:
                    self.assertEqual(restarted.current.recovery.status, "restored")
                    self.assertFalse(self.layout.pointer_file.exists())
                    self.assertFalse(candidate.root.exists())
                    self.assertEqual(self.note.read_bytes(), original)
                    restore.assert_awaited_once()

    async def test_shutdown_stop_refusal_survives_two_restarts(self):
        await self._close_in_verification(refuse=True)

    async def test_shutdown_retries_failed_block_snapshot(self):
        await self._close_in_verification(refuse=True, fail_write_once=True)

    async def test_confirmed_shutdown_keeps_restart_recovery(self):
        await self._close_in_verification(refuse=False)


class HealthCheckStopLifecycleTests(SwitchBase):
    async def test_unhealthy_upgrade_api_stop_failure_blocks_restore(self):
        import httpx

        candidate = self._candidate("1.1.0")
        proc = StopLifecycleRegressionTests._RefusesStop()
        proc.stdout = asyncio.StreamReader()
        proc.stdout.feed_data(b"62010\n")
        proc.stdout.feed_eof()
        key = self.storage.engine_start_dir
        marker = b"candidate marker while unhealthy api survives"
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)
        self.addCleanup(manager._runtime()._stop_pending.pop, key, None)

        class _UnhealthyClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get(self, url):
                return httpx.Response(503, request=httpx.Request("GET", url))

        async def spawn(*args, **kwargs):
            self.note.write_bytes(marker)
            return proc

        real_verify = engine_switch.verify_business_runtime

        with (
            self._run_patches(candidate, verify_business=real_verify),
            patch.object(manager._runtime(), "_publisher", None),
            patch.object(asyncio, "create_subprocess_exec", side_effect=spawn),
            patch.object(asyncio, "sleep", new=AsyncMock()),
            patch.object(httpx, "AsyncClient", _UnhealthyClient),
            patch.object(
                engine_recovery,
                "restore_recovery_point",
                wraps=engine_recovery.restore_recovery_point,
            ) as restore,
            patch.object(
                engine_switch,
                "_verify_import",
                new=AsyncMock(),
            ),
            patch.object(
                engine_switch,
                "_check_engine_registry",
                new=AsyncMock(),
            ),
        ):
            # Force real verify_business_runtime so ensure_api_server runs.
            await self.service.start("upgrade", "1.1.0")
            result = await self._finish(self.service)

        self.assertGreaterEqual(proc.calls, 1)
        self.assertEqual(restore.await_count, 0)
        self.assertEqual(self.note.read_bytes(), marker)
        self.assertEqual(result.status, "maintenance_blocked")
        self.assertTrue(result.maintenance)
        self.assertTrue(self.layout.pointer_file.exists())
        self.assertTrue(candidate.root.is_dir())
        self.assertIs(manager._api_processes.get(key), proc)
        self.assertIsNone(manager._runtime().running_runtime_url(self.storage))

    async def test_index_maintenance_and_restart_keep_process_on_stop_failure(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
        )

        runtime = BasicMemoryRuntime(self.root)
        key = self.storage.engine_start_dir
        proc = StopLifecycleRegressionTests._RefusesStop()
        runtime._api_processes[key] = proc  # type: ignore[assignment]
        runtime._ports[key] = 62011

        with self.assertRaises(PermissionError):
            async with runtime.index_maintenance(self.storage):
                self.fail("must not enter maintenance while process survives")
        self.assertIs(runtime._api_processes.get(key), proc)
        self.assertIsNone(runtime.running_runtime_url(self.storage))
        status = await runtime.ensure_api_server(self.storage, self.root)
        self.assertEqual(
            status, {"running": False, "reason": "Engine stop unconfirmed"}
        )

        with self.assertRaises(PermissionError):
            await runtime.restart_workspace(self.storage, self.root)
        self.assertIs(runtime._api_processes.get(key), proc)
        self.assertIsNone(runtime.running_runtime_url(self.storage))

    async def test_second_switch_is_blocked_after_unconfirmed_tree_stop(self):
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            _StopUnconfirmed,
        )

        runtime = BasicMemoryRuntime(self.root)
        key = self.storage.engine_start_dir

        class _DeadLauncher:
            pid = 0
            returncode = None

            def terminate(self) -> None:
                self.returncode = 0

            kill = terminate

            async def wait(self) -> int:
                assert self.returncode is not None
                return self.returncode

        async def unconfirmed(process):
            process.terminate()
            raise _StopUnconfirmed()

        launcher = _DeadLauncher()
        runtime._api_processes[key] = launcher  # type: ignore[assignment]
        runtime._ports[key] = 62012
        with (
            patch.object(runtime, "terminate_process", side_effect=unconfirmed) as stop,
            self.assertRaises(_StopUnconfirmed),
        ):
            await runtime.stop_workspace_apis()
        stop.assert_awaited_once_with(launcher)
        # Even though launcher.returncode is now 0, _stop_pending keeps it blocked.
        self.assertEqual(launcher.returncode, 0)
        self.assertIn(key, runtime._stop_pending)
        self.assertIsNone(runtime.running_runtime_url(self.storage))
        with self.assertRaises(_StopUnconfirmed):
            await runtime.stop_workspace_apis()


if __name__ == "__main__":
    unittest.main()
