"""Tests for deployment-wide runtime configuration."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from memora import manager
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout


class RuntimeConfigurationTests(unittest.TestCase):
    def test_sqlite_is_the_default_workspace_backend(self) -> None:
        with patch.object(manager, "POSTGRES_ADMIN_URL", None):
            self.assertEqual(
                manager.workspace_database_settings("user-id"),
                {"database_backend": "sqlite"},
            )

    def test_postgres_backend_creates_per_workspace_connection_urls(self) -> None:
        with patch.object(
            manager,
            "POSTGRES_ADMIN_URL",
            "postgresql+asyncpg://platform:secret@db:5432/platform",
        ):
            first = manager.workspace_database_settings(
                "11111111-1111-1111-1111-111111111111"
            )
            second = manager.workspace_database_settings(
                "22222222-2222-2222-2222-222222222222"
            )
        self.assertEqual(first["database_backend"], "postgres")
        self.assertNotEqual(first["database_url"], second["database_url"])
        self.assertTrue(
            first["database_url"].endswith(
                "/basic_memory_11111111111111111111111111111111"
            )
        )

    def test_workspace_process_drops_host_credentials_and_database_overrides(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = UserStorage.for_owner(Path(temporary), str(uuid4()))
            ensure_user_layout(storage)
            with patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "host-secret",
                    "BASIC_MEMORY_DATABASE_URL": "postgresql://shared",
                    "MEMORA_SECRET_KEY": "platform-secret",
                    "UNRELATED_HOST_SETTING": "host-only",
                },
            ):
                environment = manager.workspace_environment(storage)
            self.assertNotIn("OPENAI_API_KEY", environment)
            self.assertNotIn("BASIC_MEMORY_DATABASE_URL", environment)
            self.assertNotIn("MEMORA_SECRET_KEY", environment)
            self.assertNotIn("UNRELATED_HOST_SETTING", environment)
            self.assertEqual(
                environment["BASIC_MEMORY_CONFIG_DIR"], str(storage.basic_memory_dir)
            )
            self.assertEqual(
                environment["BASIC_MEMORY_HOME"], str(storage.placeholder_dir)
            )
            self.assertNotEqual(storage.placeholder_dir, storage.project_root_dir)
            self.assertEqual(
                storage.config_file,
                storage.basic_memory_dir / "config.json",
            )


class EngineStartLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_python_and_platform_update_are_rechecked_inside_the_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = await asyncio.to_thread(lambda: Path(temporary).resolve())
            storage = UserStorage.for_owner(root, str(uuid4()))
            ensure_user_layout(storage)
            events: list[str] = []

            class Lock:
                def locked(self) -> bool:
                    return False

                async def __aenter__(self):
                    events.append("lock")
                    manager._platform_update = True
                    return self

                async def __aexit__(self, *_args):
                    manager._platform_update = False

            original = manager._platform_update
            manager._platform_update = False

            def resolve(_root):
                events.append("python")
                return root / "python"

            try:
                with (
                    patch.object(manager, "_install_lock", Lock()),
                    patch.object(manager, "runtime_python", side_effect=resolve),
                    patch.object(manager, "_publisher", None),
                ):
                    result = await manager._ensure_api_server(storage, root)
                self.assertEqual(
                    result,
                    {"running": False, "reason": "Platform update in progress"},
                )
                self.assertEqual(events, ["lock"])
            finally:
                manager._platform_update = original

    async def test_switch_maintenance_blocks_writes_and_engine_starts(self):
        self.assertFalse(manager.switch_maintenance_active())
        manager.enter_switch_maintenance()
        try:
            self.assertTrue(manager.switch_maintenance_active())
            self.assertFalse(manager.claim_install())
            self.assertFalse(manager.claim_index(Path("/tmp/engine-switch-test")))
            result = await manager.ensure_api_server(
                SimpleNamespace(engine_start_dir=Path("/tmp/engine-switch-test")),
                Path("/tmp/engine-switch-test"),
            )
            self.assertFalse(result["running"])
        finally:
            manager.leave_switch_maintenance()
        self.assertFalse(manager.switch_maintenance_active())


class EngineSubprocessCwdTests(unittest.IsolatedAsyncioTestCase):
    """Engine subprocesses must not inherit /app (or a repo root with pyproject.toml)."""

    async def test_runtime_and_indexing_subprocesses_use_managed_runtime_dir_as_cwd(
        self,
    ) -> None:
        from memora.domain.engine import EmbeddingProbeConfig
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.indexing_adapter import (
            BasicMemoryIndexingAdapter,
        )
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
        )
        from memora.infrastructure.project_storage import (
            SharedEngineStorage,
            ensure_shared_layout,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = await asyncio.to_thread(lambda: Path(temporary).resolve())
            storage = SharedEngineStorage.for_root(root)
            ensure_shared_layout(storage)
            fake_python = root / "venv" / "bin" / "python"
            fake_python.parent.mkdir(parents=True, exist_ok=True)
            fake_python.write_text("", encoding="utf-8")

            recorded_cwds: list[tuple[str, str | None]] = []

            class _FakeStdout:
                async def readline(self) -> bytes:
                    return b"0\n"

            class _FakeProcess:
                def __init__(self, stdout_bytes: bytes = b'{"status":"connected"}'):
                    self.returncode: int | None = 0
                    self.pid = 424242
                    self.stdout = _FakeStdout()
                    self._stdout_bytes = stdout_bytes

                async def communicate(self, _input: bytes | None = None):
                    return (self._stdout_bytes, b"")

                async def wait(self) -> int:
                    return 0

                def terminate(self) -> None:
                    self.returncode = 0

                def kill(self) -> None:
                    self.returncode = -9

            async def fake_exec(*args, **kwargs):
                recorded_cwds.append((str(args[1]), kwargs.get("cwd")))
                return _FakeProcess()

            runtime = BasicMemoryRuntime(root)
            runtime.runtime_python = lambda _root: fake_python
            adapter = BasicMemoryIndexingAdapter(
                runtime, BasicMemoryConfigStore(root), data_root=root
            )
            probe = EmbeddingProbeConfig(
                provider="openai",
                model="test-model",
                dimensions=1024,
                api_key="test-key",
                api_base="https://example.invalid/v1",
            )

            with patch.object(asyncio, "create_subprocess_exec", side_effect=fake_exec):
                await adapter.check_storage(storage, probe)
                await adapter.rebuild_storage(storage, "main", full=False)
                # Also verify runtime_server.py passes storage.runtime_dir as cwd.
                await runtime.ensure_api_server(storage, root)

            self.assertTrue(storage.runtime_dir.is_dir())
            self.assertEqual(len(recorded_cwds), 3)
            for script, cwd in recorded_cwds:
                self.assertEqual(cwd, str(storage.runtime_dir), script)


if __name__ == "__main__":
    unittest.main()
