"""Fault injection around the single-instance maintenance coordinator."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora.infrastructure.project_storage import UserStorage, ensure_user_layout

PROJECT_NAME = "个人知识库"


def _workspace(data_root: Path, identifier: str) -> tuple[SimpleNamespace, UserStorage]:
    storage = UserStorage.for_owner(data_root, str(uuid4()))
    ensure_user_layout(storage)
    return (
        SimpleNamespace(
            id=identifier,
            owner_id=storage.owner_id,
            data_dir=str(storage.home),
        ),
        storage,
    )


class IndexJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from memora.application.indexing import IndexService
        from memora.infrastructure.engines.basic_memory import (
            runtime as runtime_module,
        )
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            bind_runtime,
        )

        self.data_root = await asyncio.to_thread(
            lambda: Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        )
        self._old_runtime = runtime_module._DEFAULT_RUNTIME
        bind_runtime(BasicMemoryRuntime(self.data_root))
        self.addCleanup(
            lambda: setattr(runtime_module, "_DEFAULT_RUNTIME", self._old_runtime)
        )
        self.workspace, self.storage = _workspace(self.data_root, "one")
        for target in (
            "memora.application.indexing.shared_engine",
            "memora.infrastructure.runtime.layout.shared_engine",
        ):
            patcher = patch(target, return_value=False)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.lock = asyncio.Lock()
        self.projects = SimpleNamespace(
            lock=lambda _: self.lock,
            sync_active=AsyncMock(),
            synchronize=AsyncMock(return_value=True),
            list_active=AsyncMock(
                return_value=[
                    SimpleNamespace(memory_project_id="id", memory_project_name="main")
                ]
            ),
            project_root=AsyncMock(
                return_value=self.storage.project_root(PROJECT_NAME)
            ),
            resolve_memory_id=AsyncMock(return_value="id"),
        )
        self.service = IndexService(self.data_root, self.projects)
        self.addAsyncCleanup(self.service.close)

    async def test_failure_restores_runtime_and_serializes_project_changes(self):
        from memora import manager
        from memora.application.indexing import IndexBusy
        from memora.application.installations import (
            InstallationBusy,
            InstallationService,
        )

        entered = asyncio.Event()
        resume = asyncio.Event()

        async def fail(*args):
            entered.set()
            await resume.wait()
            raise TimeoutError

        with (
            patch.object(self.service.embedding, "check") as check,
            patch.object(self.service.embedding, "rebuild", side_effect=fail),
            patch.object(
                manager, "ensure_api_server", return_value={"running": True}
            ) as restart,
        ):
            await self.service.save_settings(
                self.workspace, {"semantic_embedding_model": "new"}, (), True
            )
            await asyncio.wait_for(entered.wait(), 3)
            self.assertTrue(self.lock.locked())
            with self.assertRaises(InstallationBusy):
                await InstallationService(self.data_root).start("upgrade", None)
            self.assertFalse(
                await manager.restart_workspace(self.storage, self.data_root)
            )
            with self.assertRaises(IndexBusy):
                await self.service.submit(self.workspace, False)
            resume.set()
            await self.service.tasks["one"]
            check.assert_awaited_once()
            restart.assert_awaited_once()
            self.assertFalse(self.lock.locked())
            job = await self.service.current(self.workspace)
            self.assertTrue(job.settings_applied)
            self.assertEqual(job.error, "timeout")
            self.assertFalse(job.recovery_failed)

    async def test_two_workspaces_and_interruption_before_commit(self):
        from memora import manager
        from memora.application.indexing import IndexBusy

        other, _ = _workspace(self.data_root, "two")
        gate = asyncio.Event()

        async def check(*args):
            await gate.wait()

        self.assertTrue(manager.claim_install())
        try:
            with self.assertRaises(IndexBusy):
                await self.service.submit(self.workspace, False)
        finally:
            manager.release_install()
        with patch.object(self.service.embedding, "check", side_effect=check):
            first = await self.service.save_settings(
                self.workspace,
                {
                    "semantic_embedding_model": "new",
                    "semantic_embedding_api_key": "never-persist-in-job",
                },
                (),
                True,
            )
            second = await self.service.submit(other, False)
            self.assertNotEqual(first.id, second.id)
            self.assertFalse(manager.claim_install())
            self.assertEqual((await self.service.current(other)).id, second.id)
            await self.service.close()
            self.assertEqual(
                (await self.service.current(self.workspace)).status, "interrupted"
            )
            self.assertFalse(self.storage.config_file.exists())
            self.assertNotIn(
                "never-persist-in-job",
                self.storage.snapshot_file.read_text(encoding="utf-8"),
            )

    async def test_restart_reports_a_damaged_pointer_as_runtime_missing(self):
        from memora import manager
        from memora.infrastructure.runtime import environments

        layout = environments.RuntimeEnvironments.for_root(self.data_root)
        layout.pointer_file.write_text("{", encoding="utf-8")
        with patch.object(manager, "ensure_api_server", return_value={"running": True}):
            await self.service.restart(self.workspace)
            await asyncio.wait_for(self.service.tasks["one"], 3)
        updated = await self.service.current(self.workspace)
        self.assertEqual(updated.status, "failed")
        self.assertEqual(updated.error, "runtime_missing")
