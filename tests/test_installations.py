"""Offline tests for the process-owned installation and local version lookup."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora import manager
from memora.application.installations import (
    Installation,
    InstallationBusy,
    InstallationService,
)
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout
from memora.infrastructure.runtime import packages


class InstallationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "记忆系统"
        self.root.mkdir()
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)

    async def test_local_metadata_in_unicode_path_works_offline(self):
        python = packages.runtime_python(self.root)
        python.parent.mkdir(parents=True)
        python.touch()
        lib = "Lib" if os.name == "nt" else "lib/python3.13"
        dist = (
            python.parent.parent
            / lib
            / "site-packages"
            / "basic_memory-1.1.0.dist-info"
        )
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            "Name: basic-memory\nVersion: 1.1.0\nSummary: 测试\n", encoding="utf-8"
        )
        with patch.object(packages, "releases", return_value=[]) as index:
            local = await packages.installation_status(self.root, local_only=True)
            index.assert_not_awaited()
            self.assertEqual(local["version"], "1.1.0")
            self.assertEqual(await packages.installation_status(self.root), local)

    async def test_progress_duplicate_request_and_completion(self):
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            on_stage("candidate_install")
            for i in range(20):
                progress("resolving", f"package-{i}")
            entered.set()
            await finish.wait()
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=work,
        ):
            submitted = await self.service.start("install", "1.1.0")
            await asyncio.wait_for(entered.wait(), 1)
            self.assertEqual(self.service.current.id, submitted.id)
            self.assertEqual(len(self.service.current.events), 12)
            self.assertEqual(self.service.current.events[-1].package, "package-19")
            with self.assertRaises(InstallationBusy):
                await self.service.start("upgrade", "1.0.0")
            finish.set()
            await asyncio.wait_for(self.service._task, 1)
        recovered = InstallationService(self.root)
        await recovered.recover()
        self.assertEqual(recovered.current.status, "succeeded")
        self.assertEqual(recovered.current.version, "1.1.0")
        self.assertEqual(recovered.current.id, submitted.id)

    async def test_server_restart_does_not_resume_interrupted_pip(self):
        stale = Installation(action="install", target=None)
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf8"
        )
        await self.service.recover()
        self.assertEqual(self.service.current.status, "interrupted")
        self.assertIsNotNone(self.service.current.finished_at)

    async def test_failure_is_terminal_and_retryable(self):
        attempts = 0

        async def succeed(root, job, *, progress, on_stage, persist, session_factory):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise packages.InstallError("index_offline")
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=succeed,
        ):
            await self.service.start("install", "1.1.0")
            await self.service._task
            self.assertEqual(self.service.current.status, "failed")
            self.assertEqual(self.service.current.error, "index_offline")
            await self.service.start("install", "1.1.0")
            await self.service._task
            self.assertEqual(self.service.current.status, "succeeded")

    async def test_runtime_lookup_does_not_queue_behind_installer(self):
        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        lock = asyncio.Lock()
        with patch.object(manager, "_install_lock", lock):
            async with lock:
                result = await asyncio.wait_for(
                    manager.ensure_api_server(storage, self.root), 0.5
                )
                self.assertTrue(result["installing"])
                self.assertFalse(result["running"])

    async def test_release_options_are_sorted_and_exclude_yanked_or_preview(self):
        response = packages.httpx.Response(
            200,
            json={
                "releases": {
                    "1.2.0": [{}],
                    "1.10.0": [{}],
                    "1.12.0rc1": [{}],
                    "1.15.0": [{"yanked": True}],
                    "1.16.0": [],
                }
            },
            request=packages.httpx.Request("GET", "https://example.com"),
        )
        with patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)):
            catalog = await packages.installation_status(self.root)
            self.assertEqual(catalog["versions"], ["1.10.0", "1.2.0"])
            self.assertEqual(catalog["latest_version"], catalog["versions"][0])

    def test_installer_progress_excludes_raw_urls_and_paths(self):
        self.assertEqual(
            packages.pip_event("Collecting httpx>=0.28 (from basic-memory)"),
            ("resolving", "httpx"),
        )
        self.assertIsNone(packages.pip_event("Downloading https://example.org/foo.whl"))
        self.assertIsNone(packages.pip_event("Using cached /tmp/private.whl"))
        self.assertIsNone(packages.pip_event("ERROR: connection failed"))

    def test_write_count_excludes_existing_or_unrelated_packages(self):
        site = self.root / (
            "Lib/site-packages" if os.name == "nt" else "lib/python3.13/site-packages"
        )
        for name in ["old", "other", "basic_memory"]:
            path = site / (name + "-1.0.dist-info") / "RECORD"
            path.parent.mkdir(parents=True)
            path.touch()
            if name == "old":
                os.utime(path, (100, 100))
        self.assertEqual(
            packages._written(self.root, {"old", "basic-memory"}, 200_000_000_000), 1
        )
