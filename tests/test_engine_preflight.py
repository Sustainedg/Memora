"""Offline checks for candidate engine environments and preflight isolation.

These tests never start a real Basic Memory process and never touch a real
deployment: every sandbox is a fresh temporary directory and every engine
process below is a local stub script.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
import venv
from contextlib import ExitStack, asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora import manager
from memora.application import engine_preflight
from memora.infrastructure.project_storage import (
    PreflightSandbox,
    RuntimeEnvironments,
    StoragePathViolation,
    UserStorage,
    ensure_user_layout,
)
from memora.infrastructure.runtime import environments, packages
from memora.infrastructure.runtime import preflight as preflight_module
from memora.infrastructure.runtime.preflight import (
    FixtureProvider,
    IsolatedEngine,
    PreflightIsolationError,
    assert_no_references,
    copy_sandbox_tree,
    rewrite_sandbox_references,
    sandbox_environment,
    sandbox_manifest,
)
from pydantic import ValidationError


def _site_packages(env_root: Path) -> Path:
    if os.name == "nt":
        return env_root / "Lib" / "site-packages"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return env_root / "lib" / version / "site-packages"


def fake_environment(env_root: Path, version: str) -> Path:
    """Create just enough of an environment for dist-info version reading."""
    python = environments.environment_python(env_root)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    dist = _site_packages(env_root) / f"basic_memory-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        f"Name: basic-memory\nVersion: {version}\n", encoding="utf-8"
    )
    return python


def _progress(
    stage: str, package: str = "", completed: int = 0, total: int = 0
) -> None:
    return None


class RuntimePointerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()

    def test_absent_pointer_keeps_the_legacy_environment(self):
        selection = environments.active_environment(self.root)
        self.assertTrue(selection.legacy)
        self.assertIsNone(selection.environment_id)
        self.assertEqual(selection.root, self.root / "basic-memory-runtime")
        self.assertEqual(
            environments.runtime_python(self.root),
            environments.environment_python(selection.root),
        )

    def test_pointer_selects_only_its_own_environment(self):
        environment_id = str(uuid4())
        python = fake_environment(self.layout.environment_root(environment_id), "1.1.0")
        environments.write_pointer(
            self.root, environments.new_pointer(environment_id, "1.1.0")
        )
        selection = environments.active_environment(self.root)
        self.assertFalse(selection.legacy)
        self.assertEqual(selection.environment_id, environment_id)
        self.assertEqual(selection.version, "1.1.0")
        self.assertEqual(selection.python, python)
        self.assertEqual(environments.runtime_python(self.root), python)
        # A legacy environment must never win over a verified pointer.
        fake_environment(self.layout.legacy_root, "1.1.0")
        self.assertEqual(environments.runtime_python(self.root), python)

    def test_illegal_pointer_never_falls_back_to_the_old_environment(self):
        fake_environment(self.layout.legacy_root, "1.1.0")
        for payload in ("{", "{}", "[]", '{"schema_version": 2}'):
            with self.subTest(payload=payload):
                self.layout.pointer_file.write_text(payload, encoding="utf-8")
                with self.assertRaises(environments.RuntimeSelectionInvalid):
                    environments.runtime_python(self.root)

    def test_pointer_to_a_missing_or_mismatched_environment_is_refused(self):
        missing = str(uuid4())
        self.layout.pointer_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "environment_id": missing,
                    "version": "1.0.0",
                    "verified_at": "2026-01-01T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.runtime_python(self.root)
        environment_id = str(uuid4())
        fake_environment(self.layout.environment_root(environment_id), "1.0.0")
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.active_environment(self.root)

    def test_pointer_writes_only_after_version_verification(self):
        environment_id = str(uuid4())
        fake_environment(self.layout.environment_root(environment_id), "1.0.0")
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.write_pointer(
                self.root, environments.new_pointer(environment_id, "1.1.0")
            )
        self.assertFalse(self.layout.pointer_file.exists())
        environments.write_pointer(
            self.root, environments.new_pointer(environment_id, "1.0.0")
        )
        self.assertEqual(
            environments.active_environment(self.root).environment_id,
            environment_id,
        )

    def test_a_directory_at_the_pointer_path_is_refused(self):
        self.layout.pointer_file.mkdir()
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.active_environment(self.root)

    def test_a_real_virtual_environment_interpreter_is_accepted(self):
        environment_id = str(uuid4())
        env_root = self.layout.environment_root(environment_id)
        venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(env_root)
        python = environments.environment_python(env_root)
        self.assertTrue(python.is_file())
        if os.name != "nt":
            # The regression: ``venv`` links bin/python to the sibling python3.x.
            self.assertTrue(python.is_symlink())
        dist = _site_packages(env_root) / "basic_memory-1.1.0.dist-info"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "METADATA").write_text(
            "Name: basic-memory\nVersion: 1.1.0\n", encoding="utf-8"
        )
        environments.write_pointer(
            self.root, environments.new_pointer(environment_id, "1.1.0")
        )
        selection = environments.active_environment(self.root)
        self.assertFalse(selection.legacy)
        self.assertEqual(selection.python, python)
        self.assertEqual(selection.version, "1.1.0")
        self.assertEqual(selection.root, env_root)

    def test_a_linked_interpreter_directory_is_refused(self):
        if os.name == "nt":
            self.skipTest("Creating links needs extra privileges on Windows")
        environment_id = str(uuid4())
        env_root = self.layout.environment_root(environment_id)
        env_root.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "python").write_text("", encoding="utf-8")
        (env_root / "bin").symlink_to(outside, target_is_directory=True)
        dist = _site_packages(env_root) / "basic_memory-1.1.0.dist-info"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "METADATA").write_text(
            "Name: basic-memory\nVersion: 1.1.0\n", encoding="utf-8"
        )
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.write_pointer(
                self.root, environments.new_pointer(environment_id, "1.1.0")
            )

    def test_a_linked_environments_root_is_refused(self):
        if os.name == "nt":
            self.skipTest("Creating links needs extra privileges on Windows")
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        outside = root / "outside"
        outside.mkdir()
        environment_id = str(uuid4())
        fake_environment(outside / environment_id, "1.1.0")
        (root / "basic-memory-environments").symlink_to(
            outside, target_is_directory=True
        )
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.write_pointer(
                root, environments.new_pointer(environment_id, "1.1.0")
            )
        layout = RuntimeEnvironments.for_root(root)
        layout.pointer_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "environment_id": environment_id,
                    "version": "1.1.0",
                    "verified_at": "2026-01-01T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.active_environment(root)

    def test_environment_status_warns_explicitly_about_a_corrupt_pointer(self):
        fake_environment(self.layout.legacy_root, "1.0.0")
        status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "legacy")
        self.assertTrue(status["pointer_valid"])
        self.assertIsNone(status["warning"])
        self.layout.pointer_file.write_text("{", encoding="utf-8")
        broken = environments.environment_status(self.root)
        self.assertEqual(broken["status"], "invalid_pointer")
        self.assertFalse(broken["pointer_valid"])
        self.assertIn("指针损坏", str(broken["warning"]))
        self.assertNotIn(str(self.root), json.dumps(broken, ensure_ascii=False))


class CandidateInstallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()

    async def test_candidate_install_keeps_the_active_environment(self):
        async def fake_run(command, progress, time_limit):
            if "venv" in command:
                python = environments.environment_python(Path(command[-1]))
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")
                return
            version = command[-1].split("==", 1)[1]
            fake_environment(Path(command[0]).parent.parent, version)

        with patch.object(packages, "_run", side_effect=fake_run):
            candidate = await packages.install_candidate(self.root, "1.0.0", _progress)
        self.assertEqual(candidate.version, "1.0.0")
        self.assertEqual(
            candidate.root, self.layout.environment_root(candidate.environment_id)
        )
        self.assertTrue(candidate.python.is_file())
        self.assertFalse(self.layout.pointer_file.exists())
        selection = environments.active_environment(self.root)
        self.assertTrue(selection.legacy)
        self.assertNotEqual(selection.root, candidate.root)

    async def test_failed_candidate_is_removed_and_changes_nothing(self):
        async def failing_run(command, progress, time_limit):
            if "venv" in command:
                python = environments.environment_python(Path(command[-1]))
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")
                return
            raise packages.InstallError("network")

        with (
            patch.object(packages, "_run", side_effect=failing_run),
            self.assertRaises(packages.InstallError),
        ):
            await packages.install_candidate(self.root, "1.0.0", _progress)
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])
        self.assertFalse(self.layout.pointer_file.exists())

    async def test_invalid_version_and_missing_data_root_are_refused(self):
        for value in ("", "main", "1.0", "1.0.0rc1", "1" * 40):
            with self.subTest(value=value), self.assertRaises(packages.InstallError):
                await packages.install_candidate(self.root, value, _progress)
        with self.assertRaises(packages.InstallError):
            await packages.install_candidate(self.root / "missing", "1.0.0", _progress)

    async def test_install_into_an_untrusted_pointer_is_refused(self):
        self.layout.pointer_file.write_text("{oops", encoding="utf-8")
        fake_environment(self.layout.legacy_root, "1.1.0")
        with self.assertRaises(packages.InstallError) as caught:
            await packages.install_package(self.root, "1.0.0", _progress)
        self.assertEqual(str(caught.exception), "runtime_selection_invalid")
        catalog = await packages.installation_status(self.root, local_only=True)
        self.assertFalse(catalog["installed"])
        self.assertEqual(catalog["selection_error"], "invalid_runtime_pointer")
        self.assertEqual(
            environments.environment_version(self.layout.legacy_root), "1.1.0"
        )


class SandboxCopyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.source_root = self.base / "source"
        self.source_root.mkdir()
        PreflightSandbox.for_root(self.source_root).ensure()
        (self.source_root / "config").mkdir()
        (self.source_root / "config" / "config.json").write_text(
            json.dumps(
                {"projects": {"main": {"path": str(self.source_root), "mode": "local"}}}
            ),
            encoding="utf-8",
        )
        (self.source_root / "notes").mkdir()
        (self.source_root / "notes" / "周报.md").write_text(
            f"# 本周\n\n记录位置 {self.source_root}\n", encoding="utf-8"
        )
        with closing(sqlite3.connect(self.source_root / "memory.db")) as database:
            database.execute("CREATE TABLE project (id INTEGER, path TEXT)")
            database.execute(
                "INSERT INTO project VALUES (1, ?)", (str(self.source_root),)
            )
            database.commit()
        self.source_manifest = sandbox_manifest(self.source_root)

    def test_copy_rewrites_every_reference_and_keeps_the_source(self):
        target_root = self.base / "candidate"
        copy_sandbox_tree(self.source_root, target_root)
        self.assertEqual(sandbox_manifest(self.source_root), self.source_manifest)
        rewrite_sandbox_references(
            target_root,
            {str(self.source_root): str(target_root)},
            [target_root / "memory.db"],
        )
        assert_no_references(target_root, [str(self.source_root)])
        self.assertIn(
            str(target_root),
            (target_root / "config" / "config.json").read_text(encoding="utf-8"),
        )
        self.assertIn(
            str(target_root),
            (target_root / "notes" / "周报.md").read_text(encoding="utf-8"),
        )
        with closing(sqlite3.connect(target_root / "memory.db")) as database:
            row = database.execute("SELECT path FROM project").fetchone()
        self.assertEqual(row, (str(target_root),))

    def test_an_unrewritten_reference_aborts_the_candidate(self):
        target_root = self.base / "candidate"
        copy_sandbox_tree(self.source_root, target_root)
        (target_root / "engine.bin").write_bytes(
            b"\xff\x00" + str(self.source_root).encode()
        )
        rewrite_sandbox_references(
            target_root, {str(self.source_root): str(target_root)}, []
        )
        with self.assertRaises(PreflightIsolationError):
            assert_no_references(target_root, [str(self.source_root)])

    def test_overlapping_or_occupied_targets_are_refused(self):
        with self.assertRaises(PreflightIsolationError):
            copy_sandbox_tree(self.source_root, self.source_root)
        with self.assertRaises(PreflightIsolationError):
            copy_sandbox_tree(self.source_root, self.source_root / "nested")
        occupied = self.base / "occupied"
        occupied.mkdir()
        (occupied / "existing.md").write_text("# keep", encoding="utf-8")
        with self.assertRaises(PreflightIsolationError):
            copy_sandbox_tree(self.source_root, occupied)

    def test_links_inside_the_sandbox_are_refused(self):
        if os.name == "nt":
            self.skipTest("Creating links needs extra privileges on Windows")
        target_root = self.base / "candidate"
        copy_sandbox_tree(self.source_root, target_root)
        (target_root / "escape").symlink_to(self.base)
        with self.assertRaises(PreflightIsolationError):
            assert_no_references(target_root, [str(self.source_root)])


class SandboxEnvironmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.sandbox = PreflightSandbox.for_root(self.root / "sandbox").ensure()
        self.storage = UserStorage.for_owner(self.sandbox.root, str(uuid4()))
        ensure_user_layout(self.storage)

    def test_host_credentials_are_dropped(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "host-key",
                "MEMORA_SECRET_KEY": "host-secret",
                "HTTPS_PROXY": "http://proxy",
                "SOME_API_TOKEN": "host-token",
            },
        ):
            environment = sandbox_environment(self.storage, self.sandbox)
        for key in (
            "OPENAI_API_KEY",
            "MEMORA_SECRET_KEY",
            "HTTPS_PROXY",
            "SOME_API_TOKEN",
        ):
            self.assertNotIn(key, environment)
        self.assertEqual(
            environment["BASIC_MEMORY_CONFIG_DIR"],
            str(self.storage.basic_memory_dir),
        )
        self.assertEqual(environment["HOME"], str(self.sandbox.home_dir))
        self.assertEqual(environment["TMPDIR"], str(self.sandbox.temp_dir))

    def test_injected_credentials_are_refused(self):
        for extra in (
            {"OPENAI_API_KEY": "x"},
            {"SOME_API_TOKEN": "x"},
            {"MEMORA_DATA_DIR": "x"},
            {"BASIC_MEMORY_DATABASE_URL": "x"},
        ):
            with self.subTest(extra=extra), self.assertRaises(PreflightIsolationError):
                sandbox_environment(self.storage, self.sandbox, extra)


def _record(**overrides):
    values = {
        "platform_version": "0.0.2",
        "source_version": "1.1.0",
        "target_version": "1.0.0",
        "kind": "upgrade",
        "mode": "isolated",
        "database": "sqlite",
        "os": "test-os",
        "feature_config": {"embedding_model": "preflight-embed-384"},
        "cross_version": True,
        "verified": True,
    }
    values.update(overrides)
    return engine_preflight.CompatibilityRecord(**values)


class CompatibilityStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.store = engine_preflight.CompatibilityStore(self.root)

    def test_records_match_only_the_full_verification_key(self):
        record = _record()
        self.store.append(record)
        self.assertEqual(self.store.latest().id, record.id)
        matches = {
            "platform_version": "0.0.2",
            "source_version": "1.1.0",
            "target_version": "1.0.0",
            "mode": "isolated",
            "database": "sqlite",
            "operating_system": "test-os",
            "feature_config": {"embedding_model": "preflight-embed-384"},
        }
        self.assertIsNotNone(self.store.latest_for(**matches))
        for key, value in (
            ("platform_version", "0.0.3"),
            ("source_version", "1.0.0"),
            ("target_version", "1.1.0"),
            ("mode", "shared"),
            ("database", "postgres"),
            ("operating_system", "other-os"),
            ("feature_config", {"embedding_model": "other"}),
        ):
            with self.subTest(key=key):
                self.assertIsNone(self.store.latest_for(**(matches | {key: value})))

    def test_records_never_store_absolute_paths(self):
        self.store.append(_record(evidence={"projects": 5}))
        text = self.layout.compatibility_file.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), text)
        self.assertIn('"projects": 5', text)

    def test_corrupt_records_are_refused(self):
        self.layout.compatibility_file.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.records()

    def test_records_are_bounded(self):
        for index in range(55):
            self.store.append(_record(target_version=f"1.0.{index}"))
        records = self.store.records()
        self.assertEqual(len(records), 50)
        self.assertEqual(records[-1].target_version, "1.0.54")

    def test_records_reject_out_of_range_fields(self):
        for key, value in (
            ("platform_version", "0.0.2 "),
            ("target_version", "1" * 33),
            ("source_version", "../1.0.0"),
            ("os", "x" * 65),
            ("id", "not-a-uuid"),
        ):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                _record(**{key: value})

    def test_capability_list_is_bounded(self):
        capability = engine_preflight.CapabilityResult(
            name="config_read", status=engine_preflight.CapabilityStatus.PASSED
        )
        with self.assertRaises(ValidationError):
            _record(capabilities=[capability] * 33)
        record = _record(capabilities=[capability])
        self.assertEqual(record.capabilities[0].name, "config_read")

    def test_oversized_record_file_is_refused(self):
        payload = {
            "schema_version": 1,
            "records": [_record().model_dump(mode="json") for _ in range(51)],
        }
        self.layout.compatibility_file.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.records()


class SandboxConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.sandbox_root = self.root / "sandbox"
        self.sandbox = PreflightSandbox.for_root(self.sandbox_root).ensure()
        self.fixture = FixtureProvider().start()
        self.addCleanup(self.fixture.stop)

    def _plan(self, mode="isolated"):
        engines, users, owner_ids = engine_preflight._build_plans(
            self.sandbox, mode, "sqlite", {}
        )
        return engine_preflight._SandboxPlan(
            root=self.sandbox_root,
            sandbox=self.sandbox,
            mode=mode,
            database="sqlite",
            engines=engines,
            users=users,
            owner_ids=owner_ids,
            fixture=self.fixture,
        )

    async def test_isolated_configuration_is_verified_inside_the_sandbox(self):
        plan = self._plan()
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile()
        )
        evidence = await engine_preflight._check_config(plan)
        self.assertEqual(evidence["user-a"]["projects"], 3)
        self.assertEqual(evidence["user-b"]["projects"], 2)
        for engine in plan.engines:
            for project in engine.projects:
                self.assertIn(self.sandbox_root, project.root.parents)
                self.assertTrue((project.root / project.note_rel).is_file())
                self.assertTrue((project.root / project.attachment_rel).is_file())

    async def test_shared_main_must_stay_empty(self):
        plan = self._plan(mode="shared")
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile()
        )
        await engine_preflight._check_config(plan)
        main_root = plan.engines[0].main_root
        (main_root / "leak.md").write_text("# leak", encoding="utf-8")
        with self.assertRaises(engine_preflight._CapabilityError):
            await engine_preflight._check_config(plan)

    async def test_a_project_path_outside_the_sandbox_is_refused(self):
        plan = self._plan()
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile()
        )
        engine = plan.engines[0]
        config = await engine_preflight._read_config(engine)
        entries = dict(config["projects"])
        name = next(iter(entries))
        entries[name] = {"path": str(self.root / "elsewhere"), "mode": "local"}
        await engine_preflight.workspace_configs.update(
            engine.storage, {"projects": entries}
        )
        with self.assertRaises(engine_preflight._CapabilityError):
            await engine_preflight._check_config(plan)

    async def test_a_database_change_is_refused(self):
        plan = self._plan()
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile()
        )
        engine = plan.engines[0]
        await engine_preflight.workspace_configs.update(
            engine.storage,
            {
                "database_backend": "postgres",
                "database_url": "postgresql+asyncpg://user:pass@host/db",
            },
        )
        with self.assertRaises(engine_preflight._CapabilityError):
            await engine_preflight._check_config(plan)

    def test_synthetic_paths_cannot_escape_the_project(self):
        for value in ("../escape.md", "a/../../escape.md", "/absolute.md", ""):
            with self.subTest(value=value), self.assertRaises(PreflightIsolationError):
                engine_preflight._write_synthetic_file(self.sandbox_root, value, b"x")


class CapabilityVerificationTests(unittest.TestCase):
    def _results(self, *items):
        return [
            engine_preflight.CapabilityResult(name=name, status=status, reason=reason)
            for name, status, reason in items
        ]

    def test_failed_or_unverified_capabilities_block_verified(self):
        status = engine_preflight.CapabilityStatus
        passed = self._results(("config_read", status.PASSED, None))
        self.assertTrue(engine_preflight._verified(passed, cross_version=True))
        failed = self._results(
            ("config_read", status.PASSED, None),
            ("vector_search", status.FAILED, "search_timeout"),
        )
        self.assertFalse(engine_preflight._verified(failed, cross_version=True))
        unverified = self._results(
            ("config_read", status.PASSED, None),
            ("cross_version", status.UNVERIFIED, "same version"),
        )
        self.assertFalse(engine_preflight._verified(unverified, cross_version=False))
        self.assertFalse(engine_preflight._verified([], cross_version=True))

    def test_not_applicable_needs_a_reason(self):
        status = engine_preflight.CapabilityStatus
        with_reason = self._results(
            ("rerank", status.NOT_APPLICABLE, "reranker disabled in profile")
        )
        self.assertTrue(engine_preflight._verified(with_reason, cross_version=True))
        without_reason = self._results(("rerank", status.NOT_APPLICABLE, None))
        self.assertFalse(engine_preflight._verified(without_reason, cross_version=True))


class CapabilityAttributionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def _patches(self, **overrides):
        defaults = {
            "_check_config": AsyncMock(return_value={}),
            "_check_engine_start": AsyncMock(return_value={}),
            "_check_registration": AsyncMock(return_value={}),
            "_check_isolation": AsyncMock(return_value={}),
            "_check_fulltext": AsyncMock(return_value={}),
            "_check_synthetic_write_read": AsyncMock(return_value={}),
            "_check_external_changes": AsyncMock(return_value={}),
            "_check_reindex": AsyncMock(return_value={"projects": 1}),
            "_check_vector_search": AsyncMock(return_value={"projects": 1}),
            "_check_hybrid_search": AsyncMock(return_value={"projects": 1}),
            "_check_old_files_safe": AsyncMock(return_value=(None, None, None)),
        }
        defaults.update(overrides)
        return [
            patch.object(engine_preflight, name, value)
            for name, value in defaults.items()
        ]

    async def _results(self, patches):
        service = engine_preflight.EnginePreflightService(
            self.root, mode="isolated", database="sqlite"
        )
        context = ExitStack()
        with context:
            for patcher in patches:
                context.enter_context(patcher)
            return await service._run_capabilities(
                SimpleNamespace(old_project_files={}),
                SimpleNamespace(python=Path("python")),
                None,
                False,
            )

    async def test_a_vector_failure_is_attributed_to_vector_search(self):
        status = engine_preflight.CapabilityStatus
        patches = self._patches(
            _check_vector_search=AsyncMock(
                side_effect=engine_preflight._CapabilityError("search_timeout")
            )
        )
        results = {item.name: item for item in await self._results(patches)}
        self.assertEqual(results["reindex"].status, status.PASSED)
        self.assertEqual(results["vector_search"].status, status.FAILED)
        self.assertEqual(results["vector_search"].reason, "search_timeout")
        self.assertEqual(results["hybrid_search"].status, status.PASSED)
        self.assertEqual(results["rerank"].status, status.NOT_APPLICABLE)

    async def test_a_reindex_failure_leaves_later_capabilities_unverified(self):
        status = engine_preflight.CapabilityStatus
        patches = self._patches(
            _check_reindex=AsyncMock(
                side_effect=engine_preflight._CapabilityError("reindex_failed")
            )
        )
        results = {item.name: item for item in await self._results(patches)}
        self.assertEqual(results["reindex"].status, status.FAILED)
        for name in ("vector_search", "hybrid_search"):
            self.assertEqual(results[name].status, status.UNVERIFIED)
            self.assertEqual(results[name].reason, "reindex failed")


class IsolatedEngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.sandbox = PreflightSandbox.for_root(self.root / "sandbox").ensure()
        self.storage = UserStorage.for_owner(self.sandbox.root, str(uuid4()))
        ensure_user_layout(self.storage)

    def _engine(self, python: Path) -> IsolatedEngine:
        return IsolatedEngine(
            python=python,
            storage=self.storage,
            sandbox=self.sandbox,
            log_name="stub.log",
        )

    def _stub(self, source: str) -> Path:
        path = self.root / f"stub-{uuid4().hex}.py"
        path.write_text(source, encoding="utf-8")
        return path

    async def test_a_missing_interpreter_is_refused(self):
        engine = self._engine(self.root / "missing-python")
        with self.assertRaises(RuntimeError):
            await engine.start(wait_seconds=1)

    async def test_unparseable_port_output_is_refused(self):
        stub = self._stub("print('not-a-port', flush=True)\n")
        engine = self._engine(Path(sys.executable))
        with (
            patch.object(preflight_module, "_SERVER", stub),
            self.assertRaises(RuntimeError),
        ):
            await engine.start(wait_seconds=1)
        self.assertIsNone(engine.process)

    async def test_a_silent_process_is_stopped_after_the_deadline(self):
        stub = self._stub(
            "import socket, time\n"
            "with socket.socket() as s:\n"
            "    s.bind(('127.0.0.1', 0))\n"
            "    print(s.getsockname()[1], flush=True)\n"
            "time.sleep(30)\n"
        )
        engine = self._engine(Path(sys.executable))
        with (
            patch.object(preflight_module, "_SERVER", stub),
            self.assertRaises(RuntimeError),
        ):
            await engine.start(wait_seconds=1)
        self.assertIsNone(engine.process)
        self.assertIsNone(engine.url)

    async def test_a_ready_stub_is_reported_and_stopped(self):
        stub = self._stub(
            "import json, socket\n"
            "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
            "class Handler(BaseHTTPRequestHandler):\n"
            "    def log_message(self, *args):\n"
            "        pass\n"
            "    def do_GET(self):\n"
            "        body = json.dumps({'projects': [], 'default_project': None}).encode()\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(body)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(body)\n"
            "with socket.socket() as probe:\n"
            "    probe.bind(('127.0.0.1', 0))\n"
            "    port = probe.getsockname()[1]\n"
            "print(port, flush=True)\n"
            "ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()\n"
        )
        engine = self._engine(Path(sys.executable))
        with patch.object(preflight_module, "_SERVER", stub):
            url = await engine.start(wait_seconds=15)
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            self.assertEqual(engine.url, url)
        await engine.stop()
        self.assertIsNone(engine.process)
        self.assertTrue((self.sandbox.log_dir / "stub.log").is_file())


class EngineMutationLockTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.saved = (
            manager._install_requested,
            manager._platform_update,
            set(manager._index_users),
            set(manager._maintenance),
        )

    def tearDown(self):
        install, update, index_users, maintenance = self.saved
        manager._install_requested = install
        manager._platform_update = update
        manager._index_users.clear()
        manager._index_users.update(index_users)
        manager._maintenance.clear()
        manager._maintenance.update(maintenance)

    async def test_platform_update_blocks_engine_mutations(self):
        self.assertTrue(manager.claim_platform_update())
        self.assertFalse(manager.claim_install())
        self.assertFalse(manager.claim_index(self.root))
        self.assertFalse(await manager.restart_workspace(object(), self.root))
        runtime = await manager.ensure_api_server(object(), self.root)
        self.assertFalse(runtime["running"])
        self.assertEqual(runtime["reason"], "Platform update in progress")
        manager.release_platform_update()
        # An install claim still blocks indexing; the two guards are independent.
        self.assertTrue(manager.claim_install())
        self.assertFalse(manager.claim_index(self.root))
        manager.release_install()
        self.assertTrue(manager.claim_index(self.root))
        manager.release_index(self.root)

    async def test_engine_install_blocks_the_platform_update(self):
        self.assertTrue(manager.claim_install())
        try:
            self.assertFalse(manager.claim_platform_update())
        finally:
            manager.release_install()
        self.assertTrue(manager.claim_platform_update())
        manager.release_platform_update()

    async def test_candidate_reservation_keeps_a_running_engine_available(self):
        key = self.root / "engine"
        storage = SimpleNamespace(engine_start_dir=key)
        process = SimpleNamespace(returncode=None)
        manager._api_processes[key] = process
        manager._ports[key] = 4242
        self.addCleanup(manager._api_processes.pop, key, None)
        self.addCleanup(manager._ports.pop, key, None)
        async with manager.candidate_reservation():
            running = await manager.ensure_api_server(storage, self.root)
            self.assertEqual(running, {"running": True, "url": "http://127.0.0.1:4242"})
            # A workspace that would need a new process is still refused.
            other = SimpleNamespace(engine_start_dir=self.root / "other")
            refused = await manager.ensure_api_server(other, self.root)
            self.assertFalse(refused["running"])
            self.assertTrue(refused.get("installing"))


class SandboxLayoutTests(unittest.TestCase):
    def test_preflight_sandbox_rejects_links_and_non_directories(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        occupied = root / "occupied"
        occupied.write_text("not a directory", encoding="utf-8")
        with self.assertRaises(StoragePathViolation):
            PreflightSandbox.for_root(occupied)
        if os.name != "nt":
            link = root / "link"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaises(StoragePathViolation):
                PreflightSandbox.for_root(link)

    def test_runtime_environment_ids_must_be_canonical_uuids(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        layout = RuntimeEnvironments.for_root(Path(folder.name).resolve())
        for value in ("", "..", "not-a-uuid", "1" * 36):
            with self.subTest(value=value), self.assertRaises(ValueError):
                layout.environment_root(value)


class RemoveEnvironmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.base)
        self.layout.ensure_environments_root()

    def test_a_platform_candidate_is_removed(self):
        environment_id = str(uuid4())
        root = self.layout.environment_root(environment_id)
        root.mkdir()
        (root / "marker").write_text("x", encoding="utf-8")
        environments.remove_environment(self.base, environment_id)
        self.assertFalse(root.exists())
        self.assertTrue(self.layout.environments_root.is_dir())

    def test_a_linked_candidate_is_never_followed(self):
        if os.name == "nt":
            self.skipTest("Creating links needs extra privileges on Windows")
        environment_id = str(uuid4())
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.md").write_text("# keep", encoding="utf-8")
        self.layout.environment_root(environment_id).symlink_to(
            outside, target_is_directory=True
        )
        with self.assertRaises(StoragePathViolation):
            environments.remove_environment(self.base, environment_id)
        self.assertTrue((outside / "keep.md").is_file())


@asynccontextmanager
async def _permissive_reservation():
    yield


class PreflightCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()

    async def test_a_failed_preflight_removes_the_candidate_environment(self):
        root = self.root
        layout = self.layout
        environment_id = str(uuid4())
        env_root = layout.environment_root(environment_id)
        python = environments.environment_python(env_root)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        candidate = packages.CandidateEnvironment(
            environment_id=environment_id,
            root=env_root,
            python=python,
            version="1.0.0",
        )
        service = engine_preflight.EnginePreflightService(
            root, mode="isolated", database="sqlite"
        )

        async def install(*args, **kwargs):
            return candidate

        async def refuse(*args, **kwargs):
            raise engine_preflight.PreflightError("candidate_rejected")

        with (
            patch.object(manager, "candidate_reservation", _permissive_reservation),
            patch.object(manager, "install_candidate_locked", install),
            patch.object(service, "preflight_candidate", refuse),
            self.assertRaises(engine_preflight.PreflightError),
        ):
            await service.preflight_version("1.0.0")
        # The rejected candidate never becomes the active environment.
        self.assertFalse(env_root.exists())
        self.assertFalse(layout.pointer_file.exists())

    async def test_an_unverified_record_removes_the_candidate_environment(self):
        layout = self.layout
        environment_id = str(uuid4())
        env_root = layout.environment_root(environment_id)
        python = environments.environment_python(env_root)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        candidate = packages.CandidateEnvironment(
            environment_id=environment_id,
            root=env_root,
            python=python,
            version="1.0.0",
        )
        service = engine_preflight.EnginePreflightService(
            self.root, mode="isolated", database="sqlite"
        )

        async def install(*args, **kwargs):
            return candidate

        async def unverified(*args, **kwargs):
            return _record(verified=False)

        with (
            patch.object(manager, "candidate_reservation", _permissive_reservation),
            patch.object(manager, "install_candidate_locked", install),
            patch.object(service, "preflight_candidate", unverified),
        ):
            record = await service.preflight_version("1.0.0")
        self.assertFalse(record.verified)
        self.assertFalse(env_root.exists())
        self.assertFalse(layout.pointer_file.exists())

    async def test_a_verified_record_keeps_the_candidate_environment(self):
        layout = self.layout
        environment_id = str(uuid4())
        env_root = layout.environment_root(environment_id)
        python = environments.environment_python(env_root)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        candidate = packages.CandidateEnvironment(
            environment_id=environment_id,
            root=env_root,
            python=python,
            version="1.0.0",
        )
        service = engine_preflight.EnginePreflightService(
            self.root, mode="isolated", database="sqlite"
        )

        async def install(*args, **kwargs):
            return candidate

        async def verified(*args, **kwargs):
            return _record()

        with (
            patch.object(manager, "candidate_reservation", _permissive_reservation),
            patch.object(manager, "install_candidate_locked", install),
            patch.object(service, "preflight_candidate", verified),
        ):
            record = await service.preflight_version("1.0.0")
        self.assertTrue(record.verified)
        self.assertTrue(env_root.exists())


class DamagedPointerRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.pointer_file.write_text("{", encoding="utf-8")

    async def test_embedding_check_reports_a_damaged_pointer_as_unavailable(self):
        from memora.application.embedding import (
            EmbeddingRuntimeUnavailable,
            EmbeddingService,
        )

        service = EmbeddingService(self.root)
        with self.assertRaises(EmbeddingRuntimeUnavailable):
            await service.check(object(), {})
        with self.assertRaises(EmbeddingRuntimeUnavailable):
            await service.rebuild(object(), "main", False)


if __name__ == "__main__":
    unittest.main()
