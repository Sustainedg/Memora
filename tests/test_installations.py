"""Offline tests for the process-owned installation and local version lookup."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora import manager
from memora.application import engine_recovery, engine_switch
from memora.application.installations import (
    Installation,
    InstallationBusy,
    InstallationNotCancellable,
    InstallationService,
    InstallationStateInvalid,
    InstallationTargetLocked,
    should_auto_sync_engine,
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
from memora.infrastructure.runtime import environments, packages
from memora.infrastructure.runtime.environments import environment_python
from sqlalchemy.engine import make_url


def _progress(stage: str, package: str = "", completed: int = 0, total: int = 0):
    return None


def _clean_env(values: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "MEMORA_BUNDLED_ENGINE_DIR",
        "BMP_BUNDLED_ENGINE_DIR",
        "MEMORA_AUTO_SYNC_ENGINE",
        "BMP_AUTO_SYNC_ENGINE",
        "MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT",
        "MEMORA_ENGINE_INSTALL_TIMEOUT",
        "MEMORA_ENGINE_RETRY_JOB_ID",
        "BMP_ENGINE_RETRY_JOB_ID",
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
            json.dumps(
                {
                    "target": target,
                    "name": "memora_" + "a" * 32,
                    "oid": 4242,
                }
            ),
            encoding="utf-8",
        )
    return journal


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
                await self.service.start("upgrade", "1.1.0")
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

    async def test_failed_job_candidate_residue_blocks_start_after_progress_write(
        self,
    ):
        candidate_id = str(uuid4())

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            job.candidate_environment_id = candidate_id
            await persist()
            job.status = "failed"
            job.error = "network"
            await persist()

        with patch("memora.application.engine_switch.execute_switch", side_effect=work):
            await self.service.start("upgrade", "1.1.0", "key-1")
            await asyncio.wait_for(self.service._task, 2)
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "failed")
        self.assertEqual(self.service.current.candidate_environment_id, candidate_id)
        task = self.service._task
        before = (self.root / "installation.json").read_bytes()
        with patch(
            "memora.application.engine_switch.execute_switch", new=AsyncMock()
        ) as execute:
            for key in (None, "key-1"):
                with self.assertRaises(InstallationStateInvalid):
                    await self.service.start("upgrade", "1.1.0", key)
        self.assertEqual((self.root / "installation.json").read_bytes(), before)
        self.assertIs(self.service._task, task)
        self.assertEqual(self.service.current.candidate_environment_id, candidate_id)
        self.assertFalse(manager._install_lock.locked())
        execute.assert_not_awaited()

    async def test_recovery_cleanup_failure_blocks_start_and_keeps_snapshot(self):
        environment_id = str(uuid4())
        stale = Installation(
            action="upgrade",
            target="1.1.0",
            status="running",
            stage="candidate_install",
            idempotency_key="same-key",
            candidate_environment_id=environment_id,
        )
        RuntimeEnvironments.for_root(self.root).environment_root(environment_id).mkdir(
            parents=True
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        with (
            patch.object(
                environments, "remove_environment", side_effect=OSError("busy")
            ),
            patch(
                "memora.application.engine_switch.execute_switch", new=AsyncMock()
            ) as execute,
        ):
            await self.service.recover()
            self.assertTrue(self.service._unresolved_state)
            assert self.service.current is not None
            self.assertEqual(
                self.service.current.candidate_environment_id, environment_id
            )
            before = (self.root / "installation.json").read_bytes()
            self.assertIsNone(await self.service.ensure_pinned_engine())
            for key in (None, "same-key"):
                with self.assertRaises(InstallationStateInvalid):
                    await self.service.start("upgrade", "1.1.0", key)
            self.assertEqual((self.root / "installation.json").read_bytes(), before)
            self.assertIsNone(self.service._task)
            self.assertEqual(self.service.current.id, stale.id)
            self.assertFalse(manager._install_lock.locked())
            execute.assert_not_awaited()
        self.assertFalse(self.service.current.maintenance)

    async def test_terminal_persist_failure_blocks_start_without_writing(self):
        self.addCleanup(
            manager.enter_switch_maintenance
            if manager.switch_maintenance_active()
            else manager.leave_switch_maintenance
        )
        stale = Installation(
            action="install",
            target="1.1.0",
            status="running",
            stage="candidate_install",
        )
        path = self.root / "installation.json"
        path.write_text(stale.model_dump_json(), encoding="utf-8")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with patch.object(service, "_write", side_effect=OSError("disk full")):
            await service.recover()
        self.assertTrue(manager.switch_maintenance_active())
        self.assertTrue(service._unresolved_state)
        before = path.read_bytes()
        with (
            patch(
                "memora.application.engine_switch.execute_switch", new=AsyncMock()
            ) as execute,
            self.assertRaises(InstallationStateInvalid),
        ):
            await service.start("install", "1.1.0")
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNone(service._task)
        self.assertFalse(manager._install_lock.locked())
        execute.assert_not_awaited()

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
    """Child pip environment tests using a stubbed installer process."""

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

    def test_child_environment_never_forwards_deployment_retry_parameter(self):
        retry_id = str(uuid4())
        env = _clean_env(
            {
                "MEMORA_ENGINE_RETRY_JOB_ID": retry_id,
                "BMP_ENGINE_RETRY_JOB_ID": retry_id,
                "PIP_CACHE_DIR": "/explicit/cache",
            }
        )
        with patch.dict(os.environ, env, clear=True):
            child = packages._child_environment({"PIP_INDEX_URL": "https://mirror"})
            self.assertNotIn("MEMORA_ENGINE_RETRY_JOB_ID", child)
            self.assertNotIn("BMP_ENGINE_RETRY_JOB_ID", child)
            self.assertEqual(child["PIP_INDEX_URL"], "https://mirror")
            self.assertEqual(child["PIP_CACHE_DIR"], "/explicit/cache")
            self.assertEqual(os.environ["MEMORA_ENGINE_RETRY_JOB_ID"], retry_id)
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

    async def test_immediate_cancel_before_task_runs_persists_terminal_state(self):
        async def work(root, job, *, progress, on_stage, persist, session_factory):
            await asyncio.Event().wait()

        installer = AsyncMock(side_effect=work)
        with patch("memora.application.engine_switch.execute_switch", new=installer):
            self.service = InstallationService(self.root)
            self.addAsyncCleanup(self.service.close)
            started = await self.service.start("install", "1.1.0", "cancel-key")
            self.assertEqual(started.stage, "queued")
            # No scheduling opportunity is yielded before cancelling.
            result = await self.service.cancel()
            installer.assert_not_awaited()
        self.assertEqual(result.id, started.id)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, "cancelled")
        self.assertEqual(result.failed_stage, "queued")
        self.assertIsNotNone(result.finished_at)
        self.assertFalse(manager._install_lock.locked())
        self.assertFalse(manager._install_requested)
        recovered = InstallationService(self.root)
        self.addAsyncCleanup(recovered.close)
        await recovered.recover()
        assert recovered.current is not None
        self.assertEqual(recovered.current.id, started.id)
        self.assertEqual(recovered.current.status, "failed")
        self.assertEqual(recovered.current.error, "cancelled")
        self.assertIsNotNone(recovered.current.finished_at)
        # Replaying the same key returns the terminal cancelled job.
        with patch("memora.application.engine_switch.execute_switch", new=installer):
            replay = await self.service.start("install", "1.1.0", "cancel-key")
            self.assertEqual(replay.id, started.id)
            self.assertEqual(replay.status, "failed")
            installer.assert_not_awaited()

    async def test_cancel_holds_lock_until_terminal_state_is_persisted(self):
        s = self.service
        b_entered = asyncio.Event()
        b_done = asyncio.Event()
        original_finish = s._finish
        concurrent_start = asyncio.Event()

        async def delay_a(job):
            if job.error == "cancelled":

                async def other():
                    try:
                        await s.start("install", "1.1.0", "b")
                    except InstallationBusy:
                        concurrent_start.set()
                        return
                    await b_entered.wait()

                try:
                    await asyncio.wait_for(other(), 0.2)
                except TimeoutError:
                    concurrent_start.set()
            return await original_finish(job)

        async def keep_b(
            root, job, *, progress, on_stage, persist, session_factory, **kwargs
        ):
            b_entered.set()
            await b_done.wait()
            job.status = "succeeded"
            job.stage = "completed"
            await persist()

        with (
            patch.object(s, "_finish", new=delay_a),
            patch(
                "memora.application.engine_switch.execute_switch",
                side_effect=keep_b,
            ),
        ):
            a = await s.start("install", "1.1.0", "a")
            result = await s.cancel()
            disk = json.loads((self.root / "installation.json").read_text("utf-8"))
            self.assertEqual(result.id, a.id)
            self.assertEqual(s.current.id, a.id)
            self.assertEqual(disk["id"], a.id)
            self.assertEqual(disk["status"], "failed")
            self.assertEqual(disk["error"], "cancelled")
            self.assertTrue(concurrent_start.is_set())
            b = await s.start("install", "1.1.0", "b")
            self.assertNotEqual(b.id, a.id)
            await asyncio.wait_for(b_entered.wait(), 1)
            b_done.set()
            await asyncio.gather(s._task, return_exceptions=True)
            self.assertEqual(s.current.id, b.id)
            self.assertEqual(
                json.loads((self.root / "installation.json").read_text("utf-8"))["id"],
                b.id,
            )

    async def test_shutdown_reports_interrupted_not_user_cancelled(self):
        entered = asyncio.Event()

        async def work(root, job, *, progress, on_stage, persist, session_factory):
            job.stage = "candidate_install"
            on_stage("candidate_install")
            await persist()
            entered.set()
            await asyncio.Event().wait()

        with patch("memora.application.engine_switch.execute_switch", side_effect=work):
            service = InstallationService(self.root)
            await service.start("upgrade", "1.1.0")
            await asyncio.wait_for(entered.wait(), 2)
            await service.close()
        recovered = InstallationService(self.root)
        self.addAsyncCleanup(recovered.close)
        await recovered.recover()
        assert recovered.current is not None
        self.assertEqual(recovered.current.status, "interrupted")
        self.assertIsNone(recovered.current.error)
        self.assertFalse(manager.switch_maintenance_active())

    async def test_shutdown_before_first_dispatch_recovers_as_interrupted(self):
        async def work(root, job, *, progress, on_stage, persist, session_factory):
            await asyncio.Event().wait()

        installer = AsyncMock(side_effect=work)
        with patch("memora.application.engine_switch.execute_switch", new=installer):
            service = InstallationService(self.root)
            await service.start("install", "1.1.0")
            await service.close()
            installer.assert_not_awaited()
        recovered = InstallationService(self.root)
        self.addAsyncCleanup(recovered.close)
        await recovered.recover()
        assert recovered.current is not None
        self.assertEqual(recovered.current.status, "interrupted")
        self.assertIsNone(recovered.current.error)
        self.assertEqual(recovered.current.interrupted_stage, "queued")
        self.assertFalse(recovered.current.maintenance)
        # Ordinary restart does not replay the interrupted job.
        with (
            patch.dict(
                os.environ, _clean_env({"MEMORA_AUTO_SYNC_ENGINE": "1"}), clear=True
            ),
            patch("memora.application.engine_switch.execute_switch", new=installer),
        ):
            self.assertIsNone(await recovered.ensure_pinned_engine())
            installer.assert_not_awaited()


class AutoSyncTests(unittest.IsolatedAsyncioTestCase):
    """Startup decision tests with execute_switch stubbed out."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.layout = packages.RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        shared = patch.object(engine_recovery, "shared_engine", return_value=False)
        shared.start()
        self.addCleanup(shared.stop)
        self.service = InstallationService(self.root)
        self.addAsyncCleanup(self.service.close)
        self.calls: list[tuple[str, str | None, str | None]] = []
        self.job_ids: list[str] = []
        self.failures_remaining = 0

        async def succeed(
            root, job, *, progress, on_stage, persist, session_factory, **kwargs
        ):
            self.calls.append((job.action, job.target, job.idempotency_key))
            self.job_ids.append(job.id)
            if self.failures_remaining > 0:
                self.failures_remaining -= 1
                raise packages.InstallError("network")
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        patcher = patch(
            "memora.application.engine_switch.execute_switch", side_effect=succeed
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _ensure(
        self, *, auto: bool = True, retry_id: str | None = None
    ) -> Installation | None:
        values = {"MEMORA_AUTO_SYNC_ENGINE": "1"} if auto else {}
        if retry_id is not None:
            values["MEMORA_ENGINE_RETRY_JOB_ID"] = retry_id
        env = _clean_env(values)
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
        error: str | None = None,
        stage: str = "queued",
        pointer_switched: bool = False,
        candidate_environment_id: str | None = None,
    ) -> None:
        job = Installation(
            action="upgrade",
            target=target,
            status=status,
            error=error
            if error is not None
            else ("cancelled" if status == "failed" else None),
            stage=stage,
            pointer_switched=pointer_switched,
            candidate_environment_id=candidate_environment_id,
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
            assert self.service.current is not None
            self.assertIsNone(await self._ensure(retry_id=self.service.current.id))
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

    async def test_conflicting_resource_is_not_forced(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        with (
            patch.object(manager, "claim_install", return_value=False),
            self.assertRaises(InstallationBusy),
        ):
            await self._ensure()
        self.assertIsNone(self.service.current)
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

    async def test_start_rejects_non_pinned_target_before_side_effects(self):
        for target in ("0.9.0", "1.0.0", "2.0.0", "1.1"):
            with (
                self.subTest(target=target),
                self.assertRaises(InstallationTargetLocked),
            ):
                await self.service.start("install", target)
        self.assertIsNone(self.service.current)
        self.assertIsNone(self.service._task)
        self.assertFalse((self.root / "installation.json").exists())
        self.assertFalse(manager._install_lock.locked())
        normalized = await self.service.start("install", None, "none-key")
        self.assertEqual(normalized.target, "1.1.0")
        await asyncio.wait_for(self.service._task, 2)
        self.assertEqual(self.calls[0][1], "1.1.0")

    async def test_corrupt_snapshot_stops_auto_sync_and_keeps_file(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        (self.root / "installation.json").write_text("{", encoding="utf-8")
        await self._recover()
        self.assertIsNone(await self._ensure())
        self.assertIsNone(await self._ensure(retry_id=str(uuid4())))
        self.assertEqual(self.calls, [])
        self.assertEqual((self.root / "installation.json").read_text("utf-8"), "{")
        with self.assertRaises(InstallationStateInvalid):
            await self.service.start("install", "1.1.0")

    async def test_unreadable_snapshot_stops_auto_sync_and_retry(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        path = self.root / "installation.json"
        path.mkdir()
        await self._recover()
        self.assertIsNone(await self._ensure())
        self.assertIsNone(await self._ensure(retry_id=str(uuid4())))
        self.assertEqual(self.calls, [])
        self.assertTrue(path.is_dir())
        with self.assertRaises(InstallationStateInvalid):
            await self.service.start("install", "1.1.0")

    async def test_running_snapshot_retry_requires_a_later_boot(self):
        stale = Installation(
            action="install",
            target="1.1.0",
            status="running",
            stage="candidate_install",
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        await self._recover()
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "interrupted")
        self.assertIsNone(
            await self._ensure(retry_id=stale.id),
            "same boot must not retry a job that was running at startup",
        )
        self.assertEqual(self.calls, [])
        self.assertEqual(self.service.current.id, stale.id)
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])
        # The next boot reads the persisted interrupted terminal record.
        await self._recover()
        result = await self._ensure(retry_id=stale.id)
        self.assertIsNotNone(result)
        assert self.service.current is not None
        self.assertNotEqual(self.service.current.id, stale.id)
        self.assertEqual(self.service.current.status, "succeeded")

    async def test_recovery_persist_failure_blocks_retry_until_durable(self):
        stale = Installation(
            action="install",
            target="1.1.0",
            status="running",
            stage="candidate_install",
        )
        path = self.root / "installation.json"
        path.write_text(stale.model_dump_json(), encoding="utf-8")
        service = InstallationService(self.root)
        self.addAsyncCleanup(service.close)
        with patch.object(service, "_write", side_effect=OSError("disk full")):
            await service.recover()
        assert service.current is not None
        self.assertEqual(service.current.status, "interrupted")
        self.assertTrue(service._unresolved_state)
        self.assertEqual(json.loads(path.read_text("utf-8"))["status"], "running")
        self.service = service
        self.assertIsNone(await self._ensure(retry_id=stale.id))
        self.assertEqual(self.calls, [])
        # A second boot can persist recovery, but still must not retry a job
        # that was running at the start of that boot.
        await self._recover()
        self.assertIsNone(await self._ensure(retry_id=stale.id))
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(path.read_text("utf-8"))["status"], "interrupted")
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])

    async def test_candidate_cleanup_failure_keeps_unresolved_and_blocks_retry(self):
        environment_id = str(uuid4())
        candidate = self.layout.environment_root(environment_id)
        candidate.mkdir(parents=True)
        stale = Installation(
            action="install",
            target="1.1.0",
            status="running",
            stage="candidate_install",
            candidate_environment_id=environment_id,
        )
        (self.root / "installation.json").write_text(
            stale.model_dump_json(), encoding="utf-8"
        )
        with patch.object(
            environments,
            "remove_environment",
            side_effect=OSError("busy"),
        ):
            await self._recover()
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "interrupted")
        self.assertEqual(self.service.current.candidate_environment_id, environment_id)
        self.assertTrue(self.service._unresolved_state)
        self.assertTrue(candidate.is_dir())
        self.assertIsNone(await self._ensure(retry_id=stale.id))
        self.assertEqual(self.calls, [])
        await self._recover()
        assert self.service.current is not None
        self.assertEqual(self.service.current.candidate_environment_id, environment_id)
        self.assertIsNone(await self._ensure(retry_id=stale.id))
        self.assertEqual(self.calls, [])

    async def test_higher_active_version_is_not_downgraded(self):
        _fake_environment(self.layout.legacy_root, "2.0.0")
        self.assertIsNone(await self._ensure())
        self.assertEqual(self.calls, [])
        self.assertEqual(
            environments.environment_version(self.layout.legacy_root), "2.0.0"
        )
        self.assertFalse(self.layout.pointer_file.exists())

    async def test_unrecognized_installed_version_is_not_treated_as_empty(self):
        python = environment_python(self.layout.legacy_root)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        self.assertEqual(
            environments.environment_status(self.root)["status"],
            "invalid_environment",
        )
        self.assertIsNone(await self._ensure())
        self.assertEqual(self.calls, [])

    async def test_existing_engine_data_without_interpreter_runs_upgrade(self):
        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        storage.database.touch()
        storage.config_file.write_text(
            '{"database_backend": "sqlite", "projects": {"main": {"mode": "local"}}}',
            encoding="utf-8",
        )
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(self.calls[0][0], "upgrade")
        self.assertEqual(self.calls[0][1], "1.1.0")

    async def test_pg_wizard_proof_allows_first_install_and_failure_retry(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        self.failures_remaining = 1
        with patch.object(
            environments, "_verify_first_install_database", return_value=True
        ) as verify:
            first = await self._ensure()
            self.assertIsNotNone(first)
            assert self.service.current is not None
            job_a = self.service.current
            self.assertEqual((job_a.action, job_a.status), ("install", "failed"))
            self.assertEqual(job_a.error, "network")
            self.assertTrue(journal.is_file())
            first_id = job_a.id
            # A normal restart does not replay the failed first install.
            await self._recover()
            self.assertIsNone(await self._ensure())
            self.assertEqual(self.service.current.id, first_id)
            # An explicit deployment retry starts a fresh install job and
            # succeeds because the provider DB is still untouched and empty.
            await self._recover()
            second = await self._ensure(retry_id=first_id)
            self.assertIsNotNone(second)
            assert self.service.current is not None
            self.assertNotEqual(self.service.current.id, first_id)
            self.assertEqual(self.service.current.status, "succeeded")
            self.assertEqual(self.calls[-1][0], "install")
            self.assertEqual(self.calls[-1][1], "1.1.0")
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(verify.call_count, 2)

    async def test_pg_without_first_install_proof_is_not_treated_as_fresh(self):
        await _write_shared_pg_layout(self.root, proof=False, with_projects=False)
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(self.calls[0][0], "upgrade")

    async def test_pg_proof_requires_matching_target_and_valid_fields(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        with patch.object(
            environments, "_verify_first_install_database", return_value=True
        ) as verify:
            self.assertTrue(environments.first_install_proof(self.root))
            payload = json.loads(journal.read_text(encoding="utf-8"))
            for change in (
                {"target": "postgresql+asyncpg://other@db.example/other"},
                {"name": "memora_short"},
                {"name": "other_" + "a" * 32},
                {"oid": 0},
                {"oid": True},
                {"oid": "4242"},
            ):
                journal.write_text(json.dumps({**payload, **change}), encoding="utf-8")
                self.assertFalse(environments.first_install_proof(self.root), change)
            journal.write_text("{", encoding="utf-8")
            self.assertFalse(environments.first_install_proof(self.root))
            journal.write_bytes(b"\xff\xfe")
            self.assertFalse(environments.first_install_proof(self.root))
            journal.unlink()
            self.assertFalse(environments.first_install_proof(self.root))
            # Only the valid journal reaches the database verification step.
            self.assertEqual(verify.call_count, 1)

    async def test_pg_proof_requires_database_verification_at_startup(self):
        await _write_shared_pg_layout(self.root, proof=True)
        with patch.object(
            environments, "_verify_first_install_database", return_value=False
        ):
            result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(self.calls[0][0], "upgrade")

    async def test_same_version_bundled_clears_stale_provision_journal(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        bundled = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(bundled, ignore_errors=True))
        _fake_environment(bundled, "1.1.0")
        env = _clean_env(
            {
                "MEMORA_AUTO_SYNC_ENGINE": "1",
                "MEMORA_BUNDLED_ENGINE_DIR": str(bundled),
            }
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                environments, "_verify_first_install_database", return_value=True
            ) as verify,
        ):
            result = await self.service.ensure_pinned_engine()
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])
        self.assertFalse(journal.exists())
        verify.assert_not_called()
        # Once the journal is gone a later missing bundled engine cannot reuse it.
        self.assertFalse(environments.first_install_proof(self.root))
        self.assertTrue(
            engine_switch.switch_requires_recovery_point(
                self.root, [SharedEngineStorage.for_root(self.root)], None
            )
        )

    async def test_corrupt_provision_journal_never_authorizes_pg(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        payloads = {
            "invalid_utf8": b"\xff\xfe",
            "truncated_json": b'{"target":',
            "oversized": b"{" + b" " * 5000 + b"}",
            "not_object": b"[]",
        }
        for label, payload in payloads.items():
            with self.subTest(label=label):
                journal.write_bytes(payload)
                with patch.object(
                    environments,
                    "_verify_first_install_database",
                    return_value=True,
                ) as verify:
                    self.assertFalse(environments.first_install_proof(self.root), label)
                    self.assertTrue(
                        engine_switch.switch_requires_recovery_point(
                            self.root,
                            [SharedEngineStorage.for_root(self.root)],
                            None,
                        ),
                        label,
                    )
                    verify.assert_not_called()
                self.assertEqual(journal.read_bytes(), payload)
                result = await self._ensure()
                self.assertIsNotNone(result)
                self.assertEqual(self.calls[-1][0], "upgrade")

    async def test_corrupt_provision_journal_never_breaks_sqlite_startup(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(storage)
        storage.database.touch()
        storage.config_file.write_text(
            '{"database_backend": "sqlite", "projects": {}}', encoding="utf-8"
        )
        journal = self.layout.provision_journal
        payloads = (b"\xff\xfe", b'{"target":', b"{" + b" " * 5000 + b"}")
        for payload in payloads:
            with self.subTest(size=len(payload)):
                journal.write_bytes(payload)
                with patch.object(
                    environments,
                    "first_install_proof",
                    side_effect=AssertionError("proof read for sqlite"),
                ):
                    result = await self._ensure()
                self.assertIsNotNone(result)
                self.assertEqual(self.calls[-1][0], "upgrade")
                self.assertEqual(journal.read_bytes(), payload)

    async def test_malformed_engine_url_skips_startup_sync_without_probe(self):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        journal_before = journal.read_bytes()
        shared = SharedEngineStorage.for_root(self.root)
        payload = json.loads(shared.config_file.read_text(encoding="utf-8"))
        payload["database_url"] = "invalid"
        shared.config_file.write_text(json.dumps(payload), encoding="utf-8")
        config_before = shared.config_file.read_bytes()
        with (
            patch.object(
                environments,
                "_verify_first_install_database",
                side_effect=AssertionError("network probe"),
            ) as probe,
            patch.object(engine_recovery, "shared_engine", return_value=True),
        ):
            result = await self._ensure()
            self.assertTrue(
                engine_switch.switch_requires_recovery_point(self.root, [shared], None)
            )
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])
        self.assertEqual(shared.config_file.read_bytes(), config_before)
        self.assertEqual(journal.read_bytes(), journal_before)
        probe.assert_not_called()

    async def test_same_version_pin_retains_damaged_provision_journal(self):
        environment_id = str(uuid4())
        _fake_environment(self.layout.environment_root(environment_id), "1.1.0")
        environments.write_pointer(
            self.root, environments.new_pointer(environment_id, "1.1.0")
        )
        journal = await _write_shared_pg_layout(self.root, proof=True)
        journal.write_bytes(b"\xff")
        env = _clean_env({"MEMORA_AUTO_SYNC_ENGINE": "1"})
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                environments,
                "_verify_first_install_database",
                side_effect=AssertionError("network probe"),
            ) as probe,
        ):
            self.assertIsNone(await self.service.ensure_pinned_engine())
        self.assertTrue(journal.exists(), "damaged journal was deleted")
        self.assertEqual(journal.read_bytes(), b"\xff")
        probe.assert_not_called()

    async def test_discard_first_install_proof_keeps_damaged_and_removes_valid(
        self,
    ):
        journal = await _write_shared_pg_layout(self.root, proof=True)
        valid = journal.read_bytes()
        journal.write_bytes(b"\xff")
        environments.discard_first_install_proof(self.root)
        self.assertEqual(journal.read_bytes(), b"\xff")
        journal.write_bytes(valid)
        environments.discard_first_install_proof(self.root)
        self.assertFalse(journal.exists())

    async def test_bundled_pointer_higher_than_pin_blocks_sync_and_retry(self):
        for image in (True, False):
            with self.subTest(image=image):
                root = Path(tempfile.mkdtemp())
                self.addCleanup(
                    lambda path=root: shutil.rmtree(path, ignore_errors=True)
                )
                layout = packages.RuntimeEnvironments.for_root(root)
                layout.ensure_environments_root()
                self.root = root
                self.layout = layout
                self.service = InstallationService(root)
                self.addAsyncCleanup(self.service.close)
                self.calls.clear()
                bundled = root / "bundled"
                if image:
                    _fake_environment(bundled, "1.1.0")
                layout.pointer_file.write_text(
                    environments.new_bundled_pointer("1.2.0").model_dump_json(),
                    encoding="utf-8",
                )
                self._remember_failed_job(
                    status="failed", target="1.1.0", error="network"
                )
                await self._recover()
                values = {
                    "MEMORA_AUTO_SYNC_ENGINE": "1",
                    "MEMORA_ENGINE_RETRY_JOB_ID": self.service.current.id,
                }
                if image:
                    values["MEMORA_BUNDLED_ENGINE_DIR"] = str(bundled)
                with patch.dict(os.environ, _clean_env(values), clear=True):
                    self.assertIsNone(await self.service.ensure_pinned_engine())
                self.assertEqual(self.calls, [])
                pointer = environments.read_pointer(root)
                assert pointer is not None
                self.assertEqual(pointer.version, "1.2.0")

    async def test_missing_lower_bundled_pointer_still_allows_recovery_sync(self):
        layout = self.layout
        layout.pointer_file.write_text(
            environments.new_bundled_pointer("1.0.0").model_dump_json(),
            encoding="utf-8",
        )
        result = await self._ensure()
        self.assertIsNotNone(result)
        self.assertEqual(self.calls[0][0], "upgrade")
        self.assertEqual(self.calls[0][1], "1.1.0")

    async def test_higher_managed_environment_blocks_auto_sync(self):
        environment_id = str(uuid4())
        _fake_environment(self.layout.environment_root(environment_id), "2.0.0")
        self.layout.pointer_file.write_text(
            environments.new_pointer(environment_id, "2.0.0").model_dump_json(),
            encoding="utf-8",
        )
        self.assertIsNone(await self._ensure())
        self.assertEqual(self.calls, [])

    async def test_deployment_retry_id_cycle(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self.failures_remaining = 1
        first = await self._ensure()
        self.assertIsNotNone(first)
        assert self.service.current is not None
        job_a = self.service.current
        self.assertEqual(job_a.status, "failed")
        self.assertEqual(job_a.error, "network")
        self.assertEqual(len(self.calls), 1)
        first_id = job_a.id
        # Restart without the retry parameter still does not replay A.
        await self._recover()
        self.assertIsNone(await self._ensure())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.service.current.id, first_id)
        # Malformed retry ID is ignored.
        self.assertIsNone(await self._ensure(retry_id="not-a-uuid"))
        self.assertEqual(len(self.calls), 1)
        # Retrying A creates B; B fails too.
        self.failures_remaining = 1
        second = await self._ensure(retry_id=first_id)
        self.assertIsNotNone(second)
        assert self.service.current is not None
        job_b = self.service.current
        self.assertNotEqual(job_b.id, first_id)
        self.assertEqual(job_b.status, "failed")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1][0], "upgrade")
        self.assertEqual(self.calls[1][1], "1.1.0")
        assert self.calls[1][2] is not None
        self.assertTrue(self.calls[1][2].startswith(f"deploy-retry:{first_id}:"))
        second_id = job_b.id
        # Stale A ID cannot start C after B exists.
        await self._recover()
        self.assertIsNone(await self._ensure(retry_id=first_id))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.service.current.id, second_id)
        # B ID creates C which succeeds.
        third = await self._ensure(retry_id=second_id)
        self.assertIsNotNone(third)
        assert self.service.current is not None
        self.assertEqual(self.service.current.status, "succeeded")
        self.assertNotEqual(self.service.current.id, second_id)
        self.assertEqual(len(self.calls), 3)
        assert self.calls[2][2] is not None
        self.assertTrue(self.calls[2][2].startswith(f"deploy-retry:{second_id}:"))
        # Once the live environment is at the pin, restarts download nothing.
        _fake_environment(self.layout.legacy_root, "1.1.0")
        await self._recover()
        self.assertIsNone(await self._ensure())
        assert self.service.current is not None
        self.assertIsNone(await self._ensure(retry_id=self.service.current.id))
        self.assertEqual(len(self.calls), 3)

    async def test_retry_requires_switch_and_matching_conditions(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="failed", target="1.1.0", error="network")
        await self._recover()
        assert self.service.current is not None
        retry_id = self.service.current.id
        self.assertIsNone(await self._ensure(auto=False, retry_id=retry_id))
        self.assertIsNone(
            await self._ensure(retry_id="00000000-0000-0000-0000-000000000000")
        )
        self.assertIsNone(await self._ensure(retry_id=retry_id.upper()))
        self.assertEqual(self.calls, [])
        _fake_environment(self.layout.legacy_root, "1.1.0")
        self.assertIsNone(await self._ensure(retry_id=retry_id))
        self.assertEqual(self.calls, [])

    async def test_retry_accepts_old_cancelled_and_interrupted_jobs(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="failed", target="1.1.0", error="cancelled")
        await self._recover()
        assert self.service.current is not None
        cancelled_id = self.service.current.id
        result = await self._ensure(retry_id=cancelled_id)
        self.assertIsNotNone(result)
        self.assertEqual(self.calls[0][0], "upgrade")

        with tempfile.TemporaryDirectory() as other:
            root2 = Path(other)
            layout2 = packages.RuntimeEnvironments.for_root(root2)
            layout2.ensure_environments_root()
            _fake_environment(layout2.legacy_root, "1.0.0")
            stale = Installation(
                action="upgrade",
                target="1.1.0",
                status="running",
                stage="candidate_install",
            )
            (root2 / "installation.json").write_text(
                stale.model_dump_json(), encoding="utf-8"
            )
            service2 = InstallationService(root2)
            self.addAsyncCleanup(service2.close)
            await service2.recover()
            assert service2.current is not None
            self.assertEqual(service2.current.status, "interrupted")
            interrupted_id = service2.current.id
            self.calls.clear()
            self.service = service2
            self.job_ids.clear()
            self.assertIsNone(await self._ensure(retry_id=interrupted_id))
            self.assertEqual(self.calls, [])
            self.assertEqual(service2.current.id, interrupted_id)
            self.assertEqual(list(layout2.environments_root.iterdir()), [])
            # A second boot loads the durably persisted terminal record.
            service3 = InstallationService(root2)
            self.addAsyncCleanup(service3.close)
            await service3.recover()
            assert service3.current is not None
            self.assertEqual(service3.current.status, "interrupted")
            self.service = service3
            result2 = await self._ensure(retry_id=interrupted_id)
            self.assertIsNotNone(result2)
            assert service3.current is not None
            self.assertNotEqual(service3.current.id, interrupted_id)
            self.assertEqual(service3.current.status, "succeeded")

    async def test_retry_respects_install_lock_and_write_failures(self):
        _fake_environment(self.layout.legacy_root, "1.0.0")
        self._remember_failed_job(status="failed", target="1.1.0", error="network")
        await self._recover()
        assert self.service.current is not None
        retry_id = self.service.current.id
        lock = asyncio.Lock()
        await lock.acquire()
        try:
            with (
                patch.object(manager, "_install_lock", lock),
                self.assertRaises(InstallationBusy),
            ):
                await self._ensure(retry_id=retry_id)
        finally:
            lock.release()
        self.assertEqual(self.calls, [])
        with (
            patch.object(
                InstallationService, "_write", side_effect=OSError("disk full")
            ),
            self.assertRaises(OSError),
        ):
            await self._ensure(retry_id=retry_id)
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.service._task)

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

    async def test_pre_switch_interrupted_guidance_does_not_ask_to_resubmit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = InstallationService(root)
            job = Installation(
                action="upgrade",
                target="1.1.0",
                status="running",
                stage="capability_verification",
                initial_pointer_present=False,
                previous_version="1.0.0",
            )
            (root / "installation.json").write_text(
                job.model_dump_json(), encoding="utf-8"
            )
            await service.recover()
            recovered = service.job_snapshot()
            self.assertIsNotNone(recovered)
            self.assertEqual(recovered.status, "interrupted")
            self.assertFalse(recovered.maintenance)
            self.assertIn("联系部署维护人员", recovered.recovery.guidance or "")
            self.assertNotIn("请重新提交", recovered.recovery.guidance or "")
