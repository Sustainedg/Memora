"""Controlled switch, recovery point and rollback tests (offline, temp data only)."""

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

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
)
from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    UserStorage,
    ensure_user_layout,
)
from memora.infrastructure.runtime import environments
from memora.infrastructure.runtime.packages import CandidateEnvironment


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

    async def test_switch_rejects_a_non_pinned_target_version(self):
        candidate = self._candidate("1.1.0")
        with self._run_patches(candidate) as stack:
            await self.service.start("upgrade", "0.9.0")
            result = await self._finish(self.service)
            stack.installer.assert_not_awaited()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "version_locked")
        self.assertEqual(result.failed_stage, "candidate_install")
        self.assertIsNone(environments.read_pointer(self.root))

    async def test_target_none_with_same_idempotency_key_is_idempotent(self):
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
            self.assertIsNone(second.target)
            result = await self._finish(self.service)
        releases.assert_not_awaited()
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertIsNone(result.target)
        self.assertEqual(result.candidate_version, "1.1.0")
        self.assertEqual(result.version, "1.1.0")
        self.assertEqual(stack.installer.await_count, 1)

    async def test_candidate_stage_keeps_running_engine_and_local_writes(self):
        candidate = self._candidate("1.1.0")
        entered = asyncio.Event()
        finish = asyncio.Event()
        key = self.storage.engine_start_dir
        manager._api_processes[key] = type("Process", (), {"returncode": None})()
        manager._ports[key] = 4343
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)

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
                await self.service.start("upgrade", "1.2.0", "same-key")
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


class FreshInstallSwitchTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_first_install_after_postgres_wizard_config_succeeds(self):
        # First-run wizard writes deployment.json + config.json before BM is
        # ever installed. Because no prior BM runtime or local engine DB exists,
        # first install must not demand a SQLite recovery point.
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
        self.assertNotIn("backup_verification", [e.stage for e in result.events])
        pointer = environments.read_pointer(self.root)
        assert pointer is not None
        self.assertEqual(pointer.environment_id, candidate.environment_id)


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


if __name__ == "__main__":
    unittest.main()
