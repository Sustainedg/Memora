"""Fault injection around the single-instance maintenance coordinator."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


class IndexJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from basic_memory_platform.application.indexing import IndexService

        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = SimpleNamespace(id="one", data_dir=str(self.home))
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
            project_root=AsyncMock(return_value=self.home),
            resolve_memory_id=AsyncMock(return_value="id"),
        )
        self.service = IndexService(self.home, self.projects)
        self.addAsyncCleanup(self.service.close)

    async def test_failure_restores_runtime_and_serializes_project_changes(self):
        from basic_memory_platform import manager
        from basic_memory_platform.application.indexing import IndexBusy
        from basic_memory_platform.application.installations import (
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
                await InstallationService(self.home).start("upgrade", None)
            self.assertFalse(await manager.restart_workspace(self.home, self.home))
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
        from basic_memory_platform import manager
        from basic_memory_platform.application.indexing import IndexBusy

        other = SimpleNamespace(
            id="two", data_dir=self.enterContext(tempfile.TemporaryDirectory())
        )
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
            self.assertFalse((self.home / "config" / "config.json").exists())
            self.assertNotIn(
                "never-persist-in-job", (self.home / "vector-job.json").read_text()
            )
