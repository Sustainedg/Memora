"""Offline tests for the process-owned installation and local version lookup."""

import asyncio
import os
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora import manager
from memora.application.installations import (
    Installation,
    InstallationBusy,
    InstallationNotCancellable,
    InstallationService,
    should_auto_sync_engine,
)
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout
from memora.infrastructure.runtime import packages
from memora.infrastructure.runtime.environments import environment_python


def _progress(stage: str, package: str = "", completed: int = 0, total: int = 0):
    return None


def _clean_env(values: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "MEMORA_BUNDLED_ENGINE_DIR",
        "BMP_BUNDLED_ENGINE_DIR",
        "MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT",
        "MEMORA_ENGINE_INSTALL_TIMEOUT",
        "MEMORA_ENGINE_PIP_INDEX_URL",
        "BMP_ENGINE_PIP_INDEX_URL",
        "MEMORA_UPDATE_PROXY",
        "BMP_UPDATE_PROXY",
        "PIP_CACHE_DIR",
        "PIP_INDEX_URL",
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ):
        env.pop(name, None)
    env.update(values)
    return env


def _fake_environment(env_root: Path, version: str) -> Path:
    python = environment_python(env_root)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    dist = (
        env_root / "Lib" / "site-packages"
        if os.name == "nt"
        else env_root
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    ) / f"basic_memory-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        f"Name: basic-memory\nVersion: {version}\n", encoding="utf-8"
    )
    return python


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
            options = await packages.releases()
        self.assertEqual(options, ["1.10.0", "1.2.0"])

    async def test_installation_status_is_pinned_and_never_queries_pypi(self):
        with patch.object(
            packages,
            "releases",
            new=AsyncMock(side_effect=AssertionError("network used")),
        ):
            catalog = await packages.installation_status(self.root)
            local = await packages.installation_status(self.root, local_only=True)
        for payload in (catalog, local):
            self.assertEqual(payload["versions"], ["1.1.0"])
            self.assertEqual(payload["latest_version"], "1.1.0")
            self.assertFalse(payload["update_available"])
            self.assertFalse(payload["installed"])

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


class IdleTimeoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.env_root = self.root / "subprocess-venv"
        venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(self.env_root)
        self.python = environment_python(self.env_root)

    async def test_slow_but_steady_output_outlives_the_idle_window(self):
        script = (
            "import sys, time\n"
            "for i in range(4):\n"
            "    print(f'Downloading pkg{i}', flush=True)\n"
            "    time.sleep(0.35)\n"
        )
        started = time.monotonic()
        await packages._run(
            [str(self.python), "-u", "-c", script],
            _progress,
            idle_timeout=1,
            max_timeout=10,
        )
        self.assertGreater(time.monotonic() - started, 1.0)

    async def test_written_packages_refresh_activity_without_stdout(self):
        site = (
            self.env_root / "Lib" / "site-packages"
            if os.name == "nt"
            else self.env_root
            / "lib"
            / f"python{sys.version_info.major}.{sys.version_info.minor}"
            / "site-packages"
        )
        site.mkdir(parents=True, exist_ok=True)
        script = (
            "import sys, time\n"
            "print('Installing collected packages: pkg-one, pkg-two', flush=True)\n"
            "time.sleep(1.6)\n"
            "print('Successfully installed', flush=True)\n"
        )
        writer_done = asyncio.Event()

        async def write_records() -> None:
            for name, delay in (("pkg_one", 0.4), ("pkg_two", 0.55)):
                await asyncio.sleep(delay)
                dist = site / f"{name}-1.0.dist-info"
                dist.mkdir(parents=True, exist_ok=True)
                (dist / "RECORD").touch()
            writer_done.set()

        with patch.object(packages, "WRITE_POLL_INTERVAL", 0.05):
            writer = asyncio.create_task(write_records())
            try:
                await packages._run(
                    [str(self.python), "-u", "-c", script],
                    _progress,
                    idle_timeout=1.0,
                    max_timeout=10,
                )
            finally:
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)
        self.assertTrue(writer_done.is_set())

    async def test_silent_process_is_stopped_after_idle_timeout(self):
        script = "import time\ntime.sleep(10)\nprint('should not finish', flush=True)\n"
        started = time.monotonic()
        with self.assertRaises(packages.InstallError) as caught:
            await packages._run(
                [str(self.python), "-u", "-c", script],
                _progress,
                idle_timeout=0.5,
                max_timeout=10,
            )
        self.assertEqual(str(caught.exception), "idle_timeout")
        self.assertLess(time.monotonic() - started, 6.0)

    async def test_total_timeout_still_bounds_endless_progress(self):
        script = (
            "import time\n"
            "for i in range(50):\n"
            "    print(f'Downloading pkg{i}', flush=True)\n"
            "    time.sleep(0.2)\n"
        )
        with self.assertRaises(packages.InstallError) as caught:
            await packages._run(
                [str(self.python), "-u", "-c", script],
                _progress,
                idle_timeout=5,
                max_timeout=0.6,
            )
        self.assertEqual(str(caught.exception), "timeout")

    async def test_cancelled_run_kills_the_child_process(self):
        marker = self.root / "started.txt"
        script = (
            "import time\n"
            f"open({str(marker)!r}, 'w').write('started')\n"
            "time.sleep(30)\n"
        )
        task = asyncio.create_task(
            packages._run(
                [str(self.python), "-u", "-c", script],
                _progress,
                idle_timeout=30,
                max_timeout=60,
            )
        )
        deadline = time.monotonic() + 8
        for _ in range(160):
            if marker.exists() or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        self.assertTrue(marker.exists(), "child process did not start")
        started = time.monotonic()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertLess(time.monotonic() - started, 8.0)

    async def test_idle_timeout_cleans_up_candidate_environment(self):
        layout = packages.RuntimeEnvironments.for_root(self.root)
        layout.ensure_environments_root()

        async def fake_run(command, progress, **kwargs):
            if "venv" in command:
                python = environment_python(Path(command[-1]))
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")
                return
            raise packages.InstallError("idle_timeout")

        with (
            patch.object(packages, "_run", side_effect=fake_run),
            self.assertRaises(packages.InstallError),
        ):
            await packages.install_candidate(self.root, "1.1.0", _progress)
        self.assertEqual(list(layout.environments_root.iterdir()), [])


class PipEnvironmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        layout = packages.RuntimeEnvironments.for_root(self.root)
        layout.ensure_environments_root()

    async def _run_install_candidate(self):
        captured: list[tuple[list[str], dict[str, str] | None]] = []

        async def fake_run(command, progress, *, env_overrides=None, **kwargs):
            captured.append((list(command), env_overrides))
            if "venv" in command:
                python = environment_python(Path(command[-1]))
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")
                return
            version = command[-1].split("==", 1)[1]
            env_root = Path(command[0]).parent.parent
            dist = (
                env_root / "Lib" / "site-packages"
                if os.name == "nt"
                else env_root
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            ) / f"basic_memory-{version}.dist-info"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "METADATA").write_text(
                f"Name: basic-memory\nVersion: {version}\n", encoding="utf-8"
            )

        with patch.object(packages, "_run", side_effect=fake_run):
            await packages.install_candidate(self.root, "1.1.0", _progress)
        return captured

    async def test_pip_cache_index_and_proxy_are_injected(self):
        env = _clean_env(
            {
                "MEMORA_ENGINE_PIP_INDEX_URL": "https://mirror.example/simple",
                "MEMORA_UPDATE_PROXY": "http://127.0.0.1:7890",
            }
        )
        with patch.dict(os.environ, env, clear=True):
            captured = await self._run_install_candidate()
        pip_command, pip_env = next(item for item in captured if "pip" in item[0])
        self.assertIn("--timeout", pip_command)
        self.assertEqual(pip_command[pip_command.index("--timeout") + 1], "60")
        self.assertEqual(pip_command[pip_command.index("--retries") + 1], "5")
        assert pip_env is not None
        self.assertEqual(pip_env["PIP_CACHE_DIR"], str(self.root / "pip-cache"))
        self.assertTrue((self.root / "pip-cache").is_dir())
        self.assertEqual(pip_env["PIP_INDEX_URL"], "https://mirror.example/simple")
        self.assertEqual(pip_env["HTTPS_PROXY"], "http://127.0.0.1:7890")
        self.assertEqual(pip_env["HTTP_PROXY"], "http://127.0.0.1:7890")

    async def test_explicit_pip_and_proxy_environment_wins(self):
        env = _clean_env(
            {
                "MEMORA_ENGINE_PIP_INDEX_URL": "https://mirror.example/simple",
                "MEMORA_UPDATE_PROXY": "http://127.0.0.1:7890",
                "PIP_INDEX_URL": "https://explicit.example/simple",
                "HTTPS_PROXY": "http://explicit-proxy:8080",
                "PIP_CACHE_DIR": str(self.root / "explicit-cache"),
            }
        )
        with patch.dict(os.environ, env, clear=True):
            captured = await self._run_install_candidate()
        _, pip_env = next(item for item in captured if "pip" in item[0])
        assert pip_env is not None
        self.assertNotIn("PIP_INDEX_URL", pip_env)
        self.assertNotIn("HTTPS_PROXY", pip_env)
        self.assertNotIn("HTTP_PROXY", pip_env)
        self.assertNotIn("PIP_CACHE_DIR", pip_env)

    async def test_invalid_timeout_values_fall_back_to_defaults(self):
        env = _clean_env(
            {
                "MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT": "5",
                "MEMORA_ENGINE_INSTALL_TIMEOUT": "0",
            }
        )
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(packages.install_idle_timeout(), 30)
            self.assertEqual(packages.install_max_timeout(), 0)
        env = _clean_env(
            {
                "MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT": "nonsense",
                "MEMORA_ENGINE_INSTALL_TIMEOUT": "-1",
            }
        )
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                packages.install_idle_timeout(),
                packages.DEFAULT_INSTALL_IDLE_TIMEOUT,
            )
            self.assertEqual(packages.install_max_timeout(), 0)


class CancelServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)

    async def test_cancel_rejects_when_no_job_runs(self):
        with self.assertRaises(InstallationNotCancellable) as caught:
            await self.service.cancel()
        self.assertEqual(caught.exception.code, "no_running_job")

    async def test_cancel_cleans_candidate_and_releases_lock(self):
        layout = packages.RuntimeEnvironments.for_root(self.root)
        layout.ensure_environments_root()
        environment_id = str(uuid4())
        candidate = layout.environment_root(environment_id)
        candidate.mkdir(parents=True)
        entered = asyncio.Event()

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            job.stage = "candidate_install"
            job.candidate_environment_id = environment_id
            on_stage("candidate_install")
            await persist()
            entered.set()
            await asyncio.Event().wait()

        with patch("memora.application.engine_switch.execute_switch", side_effect=work):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(entered.wait(), 2)
            result = await self.service.cancel()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "cancelled")
        self.assertEqual(result.failed_stage, "candidate_install")
        self.assertIsNone(result.candidate_environment_id)
        self.assertFalse(candidate.exists())
        self.assertFalse(manager._install_lock.locked())
        self.assertFalse(manager._install_requested)

        # The service is immediately usable again.
        async def succeed(root, job, *, progress, on_stage, persist, session_factory):
            job.status = "succeeded"
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch", side_effect=succeed
        ):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(self.service._task, 2)
        self.assertEqual(self.service.current.status, "succeeded")

    async def test_cancel_is_allowed_while_job_is_still_queued(self):
        entered = asyncio.Event()

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            entered.set()
            await asyncio.Event().wait()

        with patch("memora.application.engine_switch.execute_switch", side_effect=work):
            started = await self.service.start("install", "1.1.0")
            self.assertEqual(started.stage, "queued")
            await asyncio.wait_for(entered.wait(), 2)
            result = await self.service.cancel()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "cancelled")
        self.assertEqual(result.failed_stage, "queued")
        self.assertFalse(manager._install_lock.locked())
        self.assertFalse(manager._install_requested)


class AutoSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.layout = packages.RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)
        self.calls: list[tuple[str, str | None, str | None]] = []

        async def succeed(
            root, job, *, progress, on_stage, persist, session_factory, **kwargs
        ):
            self.calls.append((job.action, job.target, job.idempotency_key))
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        patcher = patch(
            "memora.application.engine_switch.execute_switch", side_effect=succeed
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _ensure(self, *, auto: bool = True) -> Installation | None:
        env = _clean_env({"MEMORA_AUTO_SYNC_ENGINE": "1"} if auto else {})
        with patch.dict(os.environ, env, clear=True):
            result = await self.service.ensure_pinned_engine()
        if self.service._task is not None and not self.service._task.done():
            await asyncio.wait_for(self.service._task, 2)
        return result

    def _remember_failed_job(
        self,
        *,
        status: str,
        target: str | None = "1.1.0",
    ) -> None:
        job = Installation(
            action="upgrade",
            target=target,
            status=status,
            error="cancelled" if status == "failed" else None,
        )
        (self.root / "installation.json").write_text(
            job.model_dump_json(), encoding="utf-8"
        )

    async def _recover(self) -> None:
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)
        await self.service.recover()

    async def test_fresh_install_starts_install_for_pinned_version(self):
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(len(self.calls), 1)
        action, target, key = self.calls[0]
        self.assertEqual((action, target), ("install", "1.1.0"))
        assert key is not None
        self.assertTrue(key.startswith("auto-sync:1.1.0:"))

    async def test_old_engine_starts_upgrade(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(len(self.calls), 1)
        action, target, key = self.calls[0]
        self.assertEqual((action, target), ("upgrade", "1.1.0"))
        assert key is not None
        self.assertTrue(key.startswith("auto-sync:1.1.0:"))

    async def test_previous_succeeded_auto_sync_re_syncs_when_engine_disappears(self):
        first = await self._ensure()
        self.assertIsNotNone(first)
        self.assertEqual(len(self.calls), 1)
        # Simulate restart where installation.json still holds the earlier
        # succeeded auto-sync record, yet the runtime directory is absent.
        await self._recover()
        second = await self._ensure()
        self.assertIsNotNone(second)
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0][2], self.calls[1][2])

    async def test_bundled_pinned_engine_does_not_start_a_job(self):
        bundled = self.root.parent / "bundled"
        _fake_environment(bundled, "1.1.0")
        env = _clean_env(
            {
                "MEMORA_AUTO_SYNC_ENGINE": "1",
                "MEMORA_BUNDLED_ENGINE_DIR": str(bundled),
            }
        )
        with patch.dict(os.environ, env, clear=True):
            result = await self.service.ensure_pinned_engine()
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])

    async def test_interrupted_job_is_never_replayed(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="interrupted")
        await self._recover()
        result = await self._ensure()
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])

    async def test_same_target_failed_or_rolled_back_job_is_not_retried(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        for status in ("failed", "rolled_back"):
            with self.subTest(status=status):
                self._remember_failed_job(status=status, target="1.1.0")
                await self._recover()
                self.assertIsNone(await self._ensure())
                self.assertEqual(self.calls, [])

    async def test_old_failed_job_allows_sync_to_new_pinned_version(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="failed", target="1.0.0")
        await self._recover()
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(len(self.calls), 1)
        action, target, key = self.calls[0]
        self.assertEqual((action, target), ("upgrade", "1.1.0"))
        assert key is not None
        self.assertTrue(key.startswith("auto-sync:1.1.0:"))

    async def test_invalid_pointer_is_never_overwritten(self):
        self.layout.pointer_file.write_text("{", encoding="utf-8")
        result = await self._ensure()
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), "{")

    async def test_maintenance_blocked_blocks_auto_sync(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="maintenance_blocked")
        await self._recover()
        self.assertTrue(manager.switch_maintenance_active())
        try:
            self.assertIsNone(await self._ensure())
        finally:
            manager.leave_switch_maintenance()
        self.assertEqual(self.calls, [])

    async def test_switch_maintenance_blocks_auto_sync(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        manager.enter_switch_maintenance()
        try:
            self.assertIsNone(await self._ensure())
        finally:
            manager.leave_switch_maintenance()
        self.assertEqual(self.calls, [])

    async def test_pinned_installed_engine_does_not_start_a_job(self):
        _fake_environment(self.layout.legacy_root, "1.1.0")
        self.assertIsNone(await self._ensure())
        self.assertEqual(self.calls, [])

    async def test_disabled_auto_sync_never_starts_a_job(self):
        self.assertIsNone(await self._ensure(auto=False))
        self.assertEqual(self.calls, [])
        with patch.dict(
            os.environ, _clean_env({"MEMORA_AUTO_SYNC_ENGINE": "0"}), clear=True
        ):
            self.assertFalse(should_auto_sync_engine())
            self.assertIsNone(await self.service.ensure_pinned_engine())
        self.assertEqual(self.calls, [])

    def test_environment_override_and_default_precedence(self):
        from memora.application import installations

        for value, expected in (
            ("1", True),
            ("true", True),
            ("YES", True),
            ("0", False),
            ("false", False),
            ("no", False),
            ("", False),
        ):
            with patch.dict(
                os.environ,
                _clean_env({"MEMORA_AUTO_SYNC_ENGINE": value}),
                clear=True,
            ):
                self.assertEqual(
                    installations.should_auto_sync_engine(), expected, value
                )
        with patch.dict(os.environ, _clean_env({}), clear=True):
            installations.set_auto_sync_default(False)
            self.assertFalse(installations.should_auto_sync_engine())
            installations.set_auto_sync_default(True)
            try:
                self.assertTrue(installations.should_auto_sync_engine())
                with patch.dict(
                    os.environ,
                    _clean_env({"MEMORA_AUTO_SYNC_ENGINE": "0"}),
                    clear=True,
                ):
                    self.assertFalse(installations.should_auto_sync_engine())
            finally:
                installations.set_auto_sync_default(False)

    async def test_cancel_is_refused_after_the_switch_window_begins(self):
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            job.stage = "backup_verification"
            job.maintenance = True
            on_stage("backup_verification")
            await persist()
            entered.set()
            await finish.wait()
            job.status = "succeeded"
            job.stage = "completed"
            await persist()

        with patch("memora.application.engine_switch.execute_switch", side_effect=work):
            await self.service.start("upgrade", "1.1.0")
            await asyncio.wait_for(entered.wait(), 2)
            with self.assertRaises(InstallationNotCancellable) as caught:
                await self.service.cancel()
            self.assertEqual(caught.exception.code, "not_cancellable_stage")
            finish.set()
            await asyncio.wait_for(self.service._task, 2)
        self.assertEqual(self.service.current.status, "succeeded")
