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
from memora.application import engine_preflight, engine_switch
from memora.application.installations import Installation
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
        async def fake_run(
            command, progress, *, idle_timeout, max_timeout=None, env_overrides=None
        ):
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
        async def failing_run(
            command, progress, *, idle_timeout, max_timeout=None, env_overrides=None
        ):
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

    async def test_switch_refuses_an_untrusted_pointer_without_installing(self):
        self.layout.pointer_file.write_text("{oops", encoding="utf-8")
        fake_environment(self.layout.legacy_root, "1.1.0")
        job = Installation(action="upgrade", target="1.1.0")
        events: list[str] = []

        async def persist() -> None:
            return None

        async def forbidden_run(*args, **kwargs):
            raise AssertionError("installer must not run")

        with patch.object(packages, "_run", side_effect=forbidden_run):
            await engine_switch.execute_switch(
                self.root,
                job,
                progress=_progress,
                on_stage=events.append,
                persist=persist,
                run_preflight=False,
            )
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error, "runtime_selection_invalid")
        self.assertEqual(job.failed_stage, "candidate_install")
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), "{oops")
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])
        catalog = await packages.installation_status(self.root, local_only=True)
        self.assertFalse(catalog["installed"])
        self.assertEqual(catalog["selection_error"], "invalid_runtime_pointer")
        self.assertEqual(
            environments.environment_version(self.layout.legacy_root), "1.1.0"
        )

    async def test_bad_pointer_never_creates_a_legacy_environment(self):
        self.layout.pointer_file.write_text("{oops", encoding="utf-8")
        self.assertFalse(
            environments.environment_python(self.layout.legacy_root).exists()
        )
        job = Installation(action="install", target="1.1.0")

        async def persist() -> None:
            return None

        await engine_switch.execute_switch(
            self.root,
            job,
            progress=_progress,
            on_stage=lambda stage: None,
            persist=persist,
            run_preflight=False,
        )
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error, "runtime_selection_invalid")
        self.assertFalse(
            environments.environment_python(self.layout.legacy_root).exists()
        )
        self.assertFalse(self.layout.legacy_root.exists())
        self.assertEqual(self.layout.pointer_file.read_text("utf-8"), "{oops")
        self.assertEqual(list(self.layout.environments_root.iterdir()), [])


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
        source_config = self.source_root / "config" / "config.json"
        target_config = target_root / "config" / "config.json"
        original = json.loads(source_config.read_text(encoding="utf-8"))
        copied = json.loads(target_config.read_text(encoding="utf-8"))
        self.assertEqual(original["projects"]["main"]["path"], str(self.source_root))
        self.assertEqual(copied["projects"]["main"]["path"], str(target_root))
        self.assertEqual(copied["projects"]["main"]["mode"], "local")
        self.assertEqual(sandbox_manifest(self.source_root), self.source_manifest)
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

    def test_windows_style_config_values_rewrite_without_host_path_parsing(self):
        candidate = self.base / "windows-candidate"
        config_path = candidate / "config" / "config.json"
        config_path.parent.mkdir(parents=True)
        old_root = r"C:\Users\张三\资料 库\preflight"
        new_root = r"C:\Users\张三\资料 库\preflight-candidate"
        old_fixture_url = "http://127.0.0.1:4321"
        new_fixture_url = "http://127.0.0.1:43210"
        old_database_url = "postgresql+asyncpg://u:p@localhost/old_db"
        new_database_url = "postgresql+asyncpg://u:p@localhost/new_db"
        payload = {
            "projects": {
                "main": old_root,
                "p_one": {
                    "path": old_root + r"\工作 目录",
                    "mode": "local",
                    "custom": [1, True, "保留"],
                    "nested": {"x": 3},
                },
                "similar": {
                    "path": r"C:\Users\张三\资料 库\preflight-copy\其他",
                    "mode": "local",
                },
            },
            "memora_isolated_projects": {"old": old_root + r"\旧项目"},
            "default_project": "p_one",
            "semantic_embedding_cache_dir": old_root + r"\preflight-cache",
            "semantic_embedding_api_base": old_fixture_url + "/v1",
            "reranker_api_base": old_fixture_url + "/v1",
            "database_url": old_database_url,
            "count": 7,
            "enabled": True,
            "tags": ["a", 2],
            "unknown": "keep-me",
        }
        config_path.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        rewrite_sandbox_references(
            candidate,
            {
                old_root: new_root,
                "127.0.0.1:4321": "127.0.0.1:43210",
                old_fixture_url: new_fixture_url,
                old_database_url: new_database_url,
                "old_db": "new_db",
            },
            [],
            [config_path],
        )
        rewritten = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(rewritten["projects"]["main"], new_root)
        self.assertEqual(
            rewritten["projects"]["p_one"]["path"], new_root + r"\工作 目录"
        )
        self.assertEqual(rewritten["projects"]["p_one"]["custom"], [1, True, "保留"])
        self.assertEqual(rewritten["projects"]["p_one"]["nested"], {"x": 3})
        self.assertEqual(
            rewritten["projects"]["similar"]["path"],
            r"C:\Users\张三\资料 库\preflight-copy\其他",
        )
        self.assertEqual(
            rewritten["memora_isolated_projects"]["old"], new_root + r"\旧项目"
        )
        self.assertEqual(rewritten["default_project"], "p_one")
        self.assertEqual(
            rewritten["semantic_embedding_cache_dir"], new_root + r"\preflight-cache"
        )
        self.assertEqual(
            rewritten["semantic_embedding_api_base"], new_fixture_url + "/v1"
        )
        self.assertEqual(rewritten["reranker_api_base"], new_fixture_url + "/v1")
        self.assertEqual(rewritten["database_url"], new_database_url)
        for key in ("count", "enabled", "tags", "unknown"):
            self.assertEqual(rewritten[key], payload[key])

    def test_unchanged_config_and_text_keep_exact_bytes(self):
        target_root = self.base / "unchanged-candidate"
        copy_sandbox_tree(self.source_root, target_root)
        config_path = target_root / "config" / "config.json"
        original_config = config_path.read_bytes()
        note_path = target_root / "notes" / "周报.md"
        note_path.write_text("# 无路径正文\n\n保持原样。\n", encoding="utf-8")
        original_note = note_path.read_bytes()
        rewrite_sandbox_references(
            target_root,
            {str(self.base / "unrelated-source"): str(target_root)},
            [target_root / "memory.db"],
        )
        self.assertEqual(config_path.read_bytes(), original_config)
        self.assertEqual(note_path.read_bytes(), original_note)

    def test_markdown_and_sqlite_rewrite_paths_and_ports(self):
        source = self.base / "port-source"
        target = self.base / "port-target"
        source.mkdir()
        (source / "notes").mkdir()
        (source / "notes" / "周报.md").write_text(
            f"记录位置 {source}\n"
            f"相似目录 {source}-copy\n"
            "提供方 http://127.0.0.1:4321/v1\n"
            "保留正文 4321\n",
            encoding="utf-8",
        )
        with closing(sqlite3.connect(source / "memory.db")) as database:
            database.execute(
                "CREATE TABLE project (id INTEGER, path TEXT, similar TEXT, note TEXT)"
            )
            database.execute(
                "INSERT INTO project VALUES (1, ?, ?, ?)",
                (
                    str(source),
                    f"{source}-copy",
                    "提供方 http://127.0.0.1:4321/v1 保留 4321",
                ),
            )
            database.execute("CREATE TABLE numbers (value INTEGER)")
            database.execute("INSERT INTO numbers VALUES (4321)")
            database.commit()
        original_manifest = sandbox_manifest(source)
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(
            target,
            {
                str(source): str(target),
                "127.0.0.1:4321": "127.0.0.1:43210",
                "http://127.0.0.1:4321": "http://127.0.0.1:43210",
            },
            [target / "memory.db"],
        )
        self.assertEqual(sandbox_manifest(source), original_manifest)
        note = (target / "notes" / "周报.md").read_text(encoding="utf-8")
        self.assertIn(f"记录位置 {target}\n", note)
        self.assertIn(f"相似目录 {source}-copy\n", note)
        self.assertIn("提供方 http://127.0.0.1:43210/v1\n", note)
        self.assertIn("保留正文 4321\n", note)
        with closing(sqlite3.connect(target / "memory.db")) as database:
            row = database.execute(
                "SELECT path, similar, note FROM project WHERE id = 1"
            ).fetchone()
            number = database.execute("SELECT value FROM numbers").fetchone()
        self.assertEqual(row[0], str(target))
        self.assertEqual(row[1], f"{source}-copy")
        self.assertEqual(row[2], "提供方 http://127.0.0.1:43210/v1 保留 4321")
        self.assertEqual(number, (4321,))
        preflight_module.assert_no_references(target, [str(source)])

    def test_residual_check_uses_the_same_boundary_semantics_as_rewrite(self):
        source = self.base / "boundary-source"
        target = self.base / "boundary-target"
        source.mkdir()
        (source / "notes").mkdir()
        (source / "notes" / "相似.md").write_text(
            f"相似目录 {source}-copy\n", encoding="utf-8"
        )
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(target, {str(source): str(target)}, [])
        preflight_module.assert_no_references(target, [str(source)])
        (target / "notes" / "stale.md").write_text(
            f"未迁移引用 {source}\n", encoding="utf-8"
        )
        with self.assertRaises(PreflightIsolationError):
            preflight_module.assert_no_references(target, [str(source)])

    def test_sqlite_without_rowid_matches_regular_table_rewrite(self):
        source = self.base / "sqlite-source"
        target = self.base / "sqlite-target"
        source.mkdir()
        old_url = "http://127.0.0.1:4321/v1"
        new_url = "http://127.0.0.1:43210/v1"
        with closing(sqlite3.connect(source / "memory.db")) as database:
            database.execute(
                "CREATE TABLE regular ("
                "id INTEGER PRIMARY KEY, path TEXT, similar TEXT, note TEXT, number INTEGER)"
            )
            database.execute(
                "CREATE TABLE strict ("
                "k TEXT PRIMARY KEY, path TEXT, similar TEXT, note TEXT, "
                "number INTEGER) WITHOUT ROWID"
            )
            database.execute(
                "CREATE TABLE composite ("
                "k1 TEXT, k2 INTEGER, path TEXT, similar TEXT, "
                "PRIMARY KEY (k1, k2)) WITHOUT ROWID"
            )
            values = (
                str(source),
                f"{source}-copy",
                f"提供方 {old_url} 保留 4321",
                4321,
            )
            database.execute("INSERT INTO regular VALUES (1, ?, ?, ?, ?)", values)
            database.execute(
                "INSERT INTO strict VALUES (?, ?, ?, ?, ?)",
                ("row-1", *values),
            )
            database.execute(
                "INSERT INTO composite VALUES (?, ?, ?, ?)",
                ("row", 1, values[0], values[1]),
            )
            database.commit()
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(
            target,
            {
                str(source): str(target),
                "127.0.0.1:4321": "127.0.0.1:43210",
                "http://127.0.0.1:4321": "http://127.0.0.1:43210",
            },
            [target / "memory.db"],
        )
        expected = (
            str(target),
            f"{source}-copy",
            f"提供方 {new_url} 保留 4321",
            4321,
        )
        with closing(sqlite3.connect(target / "memory.db")) as database:
            regular = database.execute(
                "SELECT path, similar, note, number FROM regular WHERE id = 1"
            ).fetchone()
            strict = database.execute(
                "SELECT path, similar, note, number FROM strict WHERE k = 'row-1'"
            ).fetchone()
            composite = database.execute(
                "SELECT path, similar FROM composite WHERE k1 = 'row' AND k2 = 1"
            ).fetchone()
        self.assertEqual(regular, expected)
        self.assertEqual(strict, expected)
        self.assertEqual(composite, (str(target), f"{source}-copy"))

    def test_sqlite_declared_rowid_column_preserves_each_record(self):
        source = self.base / "rowid-name-source"
        target = self.base / "rowid-name-target"
        source.mkdir()
        with closing(sqlite3.connect(source / "memory.db")) as database:
            database.execute(
                "CREATE TABLE records ("
                "_rowid_ TEXT, label TEXT, path TEXT, note BLOB, nullable TEXT)"
            )
            database.executemany(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        "shared",
                        name,
                        str(source / name),
                        b"\x00\xff" + name.encode("ascii"),
                        None,
                    )
                    for name in ("alpha", "beta")
                ],
            )
            database.commit()
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(
            target, {str(source): str(target)}, [target / "memory.db"]
        )
        with closing(sqlite3.connect(target / "memory.db")) as database:
            actual = database.execute(
                "SELECT _rowid_, label, path, note, nullable "
                "FROM records ORDER BY label"
            ).fetchall()
        self.assertEqual(
            actual,
            [
                (
                    "shared",
                    name,
                    str(target / name),
                    b"\x00\xff" + name.encode("ascii"),
                    None,
                )
                for name in ("alpha", "beta")
            ],
        )
        preflight_module.assert_no_references(target, [str(source)])

    def test_sqlite_update_keeps_unchanged_columns_out_of_set_clause(self):
        source = self.base / "trigger-source"
        target = self.base / "trigger-target"
        source.mkdir()
        with closing(sqlite3.connect(source / "memory.db")) as database:
            database.executescript(
                "CREATE TABLE project ("
                "id INTEGER PRIMARY KEY, path TEXT, title TEXT);"
                "CREATE TABLE title_history (title TEXT);"
                "CREATE TRIGGER log_title AFTER UPDATE OF title ON project "
                "BEGIN INSERT INTO title_history VALUES (NEW.title); END;"
            )
            database.execute(
                "INSERT INTO project VALUES (1, ?, ?)",
                (str(source), "unchanged"),
            )
            database.commit()
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(
            target, {str(source): str(target)}, [target / "memory.db"]
        )
        with closing(sqlite3.connect(target / "memory.db")) as database:
            self.assertEqual(
                database.execute("SELECT path, title FROM project").fetchone(),
                (str(target), "unchanged"),
            )
            self.assertEqual(
                database.execute("SELECT count(*) FROM title_history").fetchone()[0],
                0,
            )

    def test_sqlite_table_without_reliable_row_key_is_refused(self):
        source = self.base / "ambiguous-source"
        source.mkdir()
        database_path = source / "memory.db"
        with closing(sqlite3.connect(database_path)) as database:
            database.execute(
                'CREATE TABLE ambiguous ("rowid" TEXT, "_rowid_" TEXT, '
                '"oid" TEXT, path TEXT)'
            )
            database.executemany(
                "INSERT INTO ambiguous VALUES (?, ?, ?, ?)",
                [
                    ("same", "same", "same", str(source / "one")),
                    ("same", "same", "same", str(source / "two")),
                ],
            )
            database.commit()
        original = database_path.read_bytes()
        with self.assertRaises(PreflightIsolationError):
            rewrite_sandbox_references(
                source,
                {
                    str(source / "one"): str(self.base / "new-one"),
                    str(source / "two"): str(self.base / "new-two"),
                },
                [database_path],
            )
        self.assertEqual(database_path.read_bytes(), original)

    def test_sqlite_without_rowid_table_options_are_recognized(self):
        for options in (
            "WITHOUT ROWID",
            "STRICT, WITHOUT ROWID",
            "WITHOUT ROWID, STRICT",
            "WITHOUT  ROWID",
        ):
            with self.subTest(options=options):
                folder = self.base / f"options-{uuid4().hex}"
                folder.mkdir()
                database_path = folder / "memory.db"
                with closing(sqlite3.connect(database_path)) as database:
                    database.execute(
                        "CREATE TABLE items (id INTEGER PRIMARY KEY, path TEXT) "
                        + options
                    )
                    database.execute(
                        "INSERT INTO items VALUES (1, ?)", (str(folder / "source"),)
                    )
                    database.commit()
                rewrite_sandbox_references(
                    folder,
                    {str(folder / "source"): str(folder / "target")},
                    [database_path],
                )
                with closing(sqlite3.connect(database_path)) as database:
                    row = database.execute("SELECT * FROM items").fetchone()
                self.assertEqual(row, (1, str(folder / "target")))

    def test_sqlite_nullable_fallback_keys_are_refused_without_partial_changes(
        self,
    ):
        for name, schema, insert in (
            (
                "single-null",
                "CREATE TABLE a_valid ("
                "rowid TEXT, _rowid_ TEXT, oid TEXT, "
                "id TEXT PRIMARY KEY, path TEXT);"
                "CREATE TABLE b_nullable ("
                "rowid TEXT, _rowid_ TEXT, oid TEXT, "
                "id TEXT PRIMARY KEY, path TEXT)",
                [
                    ("a_valid", ("ok", "old-a")),
                    ("b_nullable", (None, "old-b")),
                ],
            ),
            (
                "composite-null",
                "CREATE TABLE a_valid ("
                "rowid TEXT, _rowid_ TEXT, oid TEXT, "
                "id TEXT PRIMARY KEY, path TEXT);"
                "CREATE TABLE b_composite ("
                "rowid TEXT, _rowid_ TEXT, oid TEXT, "
                "k1 TEXT, k2 TEXT, path TEXT, PRIMARY KEY (k1, k2))",
                [
                    ("a_valid", ("ok", "old-a")),
                    ("b_composite", (None, "x", "old-b")),
                ],
            ),
        ):
            with self.subTest(name=name):
                folder = self.base / f"nullable-{uuid4().hex}"
                folder.mkdir()
                database_path = folder / "memory.db"
                with closing(sqlite3.connect(database_path)) as database:
                    database.executescript(schema)
                    for table, values in insert:
                        if table in {"a_valid", "b_nullable"}:
                            database.execute(
                                f"INSERT INTO {table} (id, path) VALUES (?, ?)",
                                values,
                            )
                        else:
                            database.execute(
                                f"INSERT INTO {table} (k1, k2, path) VALUES (?, ?, ?)",
                                values,
                            )
                    database.commit()
                old_a = str(folder / "old-a")
                old_b = str(folder / "old-b")
                with closing(sqlite3.connect(database_path)) as database:
                    database.execute(
                        "UPDATE a_valid SET path = ? WHERE id = 'ok'", (old_a,)
                    )
                    if name == "single-null":
                        database.execute(
                            "UPDATE b_nullable SET path = ? WHERE id IS NULL",
                            (old_b,),
                        )
                    else:
                        database.execute(
                            "UPDATE b_composite SET path = ? "
                            "WHERE k1 IS NULL AND k2 = 'x'",
                            (old_b,),
                        )
                    database.commit()
                replacements = {
                    str(folder / "old-a"): str(folder / "new-a"),
                    str(folder / "old-b"): str(folder / "new-b"),
                }
                with self.assertRaises(PreflightIsolationError):
                    rewrite_sandbox_references(folder, replacements, [database_path])
                with closing(sqlite3.connect(database_path)) as database:
                    self.assertEqual(
                        database.execute(
                            "SELECT path FROM a_valid WHERE id = 'ok'"
                        ).fetchone(),
                        (old_a,),
                    )
                    if name == "single-null":
                        self.assertEqual(
                            database.execute(
                                "SELECT path FROM b_nullable WHERE id IS NULL"
                            ).fetchone(),
                            (old_b,),
                        )
                    else:
                        self.assertEqual(
                            database.execute(
                                "SELECT path FROM b_composite "
                                "WHERE k1 IS NULL AND k2 = 'x'"
                            ).fetchone(),
                            (old_b,),
                        )

    def test_sqlite_non_null_fallback_key_updates_normally(self):
        folder = self.base / f"fallback-{uuid4().hex}"
        folder.mkdir()
        database_path = folder / "memory.db"
        with closing(sqlite3.connect(database_path)) as database:
            database.execute(
                "CREATE TABLE items ("
                "rowid TEXT, _rowid_ TEXT, oid TEXT, "
                "id TEXT PRIMARY KEY, path TEXT)"
            )
            database.execute(
                "INSERT INTO items (id, path) VALUES ('key', ?)",
                (str(folder / "old"),),
            )
            database.commit()
        rewrite_sandbox_references(
            folder,
            {str(folder / "old"): str(folder / "new")},
            [database_path],
        )
        with closing(sqlite3.connect(database_path)) as database:
            self.assertEqual(
                database.execute("SELECT path FROM items").fetchone(),
                (str(folder / "new"),),
            )

    def test_sqlite_distinct_table_names_keep_own_rowid_flag(self):
        folder = self.base / f"catalog-{uuid4().hex}"
        folder.mkdir()
        database_path = folder / "memory.db"
        with closing(sqlite3.connect(database_path)) as database:
            database.executescript(
                'CREATE TABLE "Straße" (id TEXT PRIMARY KEY, path TEXT) WITHOUT ROWID;'
                'CREATE TABLE "STRASSE" (id TEXT, path TEXT);'
                "INSERT INTO \"Straße\" VALUES ('a', 'placeholder');"
                "INSERT INTO \"STRASSE\" VALUES ('b', 'placeholder');"
            )
            database.execute(
                "UPDATE \"Straße\" SET path = ? WHERE id = 'a'",
                (str(folder / "old-a"),),
            )
            database.execute(
                "UPDATE \"STRASSE\" SET path = ? WHERE id = 'b'",
                (str(folder / "old-b"),),
            )
            database.commit()
        rewrite_sandbox_references(
            folder,
            {
                str(folder / "old-a"): str(folder / "new-a"),
                str(folder / "old-b"): str(folder / "new-b"),
            },
            [database_path],
        )
        with closing(sqlite3.connect(database_path)) as database:
            self.assertEqual(
                database.execute('SELECT path FROM "Straße"').fetchone(),
                (str(folder / "new-a"),),
            )
            self.assertEqual(
                database.execute('SELECT path FROM "STRASSE"').fetchone(),
                (str(folder / "new-b"),),
            )

    def test_sqlite_zero_row_update_rolls_back_earlier_writes(self):
        for journal in ("delete", "wal"):
            with self.subTest(journal=journal):
                folder = self.base / f"rollback-{journal}-{uuid4().hex}"
                folder.mkdir()
                database_path = folder / "memory.db"
                old_a = str(folder / "old-a")
                old_b = str(folder / "old-b")
                with closing(sqlite3.connect(database_path)) as database:
                    self.assertEqual(
                        database.execute("PRAGMA journal_mode=" + journal).fetchone()[
                            0
                        ],
                        journal,
                    )
                    database.executescript(
                        "CREATE TABLE items (id INTEGER PRIMARY KEY, path TEXT);"
                        "CREATE TABLE touched (n INTEGER);"
                        "CREATE TRIGGER count_changes AFTER UPDATE OF path ON items "
                        "BEGIN INSERT INTO touched VALUES (1); END;"
                        "CREATE TRIGGER stop_second BEFORE UPDATE OF path ON items "
                        "WHEN EXISTS (SELECT 1 FROM touched) "
                        "BEGIN SELECT RAISE(IGNORE); END;"
                    )
                    database.executemany(
                        "INSERT INTO items VALUES (?, ?)",
                        [(1, old_a), (2, old_b)],
                    )
                    database.commit()
                with self.assertRaisesRegex(PreflightIsolationError, "exactly one row"):
                    rewrite_sandbox_references(
                        folder,
                        {
                            old_a: str(folder / "new-a"),
                            old_b: str(folder / "new-b"),
                        },
                        [database_path],
                    )
                with closing(sqlite3.connect(database_path)) as database:
                    self.assertEqual(
                        database.execute(
                            "SELECT id, path FROM items ORDER BY id"
                        ).fetchall(),
                        [(1, old_a), (2, old_b)],
                    )
                    self.assertEqual(
                        database.execute("SELECT * FROM touched").fetchall(), []
                    )
                    self.assertEqual(
                        database.execute("PRAGMA integrity_check").fetchone(),
                        ("ok",),
                    )

    def test_sqlite_without_table_list_metadata_falls_back_to_schema_options(self):
        folder = self.base / f"fallback-options-{uuid4().hex}"
        folder.mkdir()
        database_path = folder / "memory.db"
        with closing(sqlite3.connect(database_path)) as database:
            database.set_authorizer(
                lambda op, name, *rest: (
                    sqlite3.SQLITE_IGNORE
                    if op == sqlite3.SQLITE_PRAGMA and name == "table_list"
                    else sqlite3.SQLITE_OK
                )
            )
            self.assertEqual(database.execute("PRAGMA table_list").fetchall(), [])
            for suffix, expected in (
                ("", False),
                ("STRICT", False),
                ("WITHOUT ROWID", True),
                ("WITHOUT ROWID, STRICT", True),
                ("STRICT, WITHOUT ROWID", True),
                ("WITHOUT  ROWID", True),
            ):
                with self.subTest(suffix=suffix):
                    sql = (
                        "CREATE TABLE items ("
                        "id TEXT PRIMARY KEY, "
                        "path TEXT DEFAULT 'WITHOUT ROWID') " + suffix
                    )
                    database.execute(sql)
                    ddl = database.execute(
                        "SELECT sql FROM sqlite_master WHERE name='items'"
                    ).fetchone()[0]
                    self.assertEqual(
                        preflight_module._sqlite_without_rowid(database, "items", ddl),
                        expected,
                    )
                    database.execute("DROP TABLE items")

    def test_markdown_rewrite_preserves_original_newline_bytes(self):
        source = self.base / "newline-source"
        target = self.base / "newline-target"
        source.mkdir()
        (source / "notes").mkdir()
        note = source / "notes" / "换行.md"
        note.write_bytes(
            b"title\r\n" + f"位置 {source}\r\n".encode() + b"keep\r\nmixed\nline\n"
        )
        copy_sandbox_tree(source, target)
        rewrite_sandbox_references(target, {str(source): str(target)}, [])
        self.assertEqual(
            (target / "notes" / "换行.md").read_bytes(),
            b"title\r\n" + f"位置 {target}\r\n".encode() + b"keep\r\nmixed\nline\n",
        )

    def test_corrupt_or_unwritable_managed_config_aborts_and_cleans_temp(self):
        target_root = self.base / "corrupt-candidate"
        copy_sandbox_tree(self.source_root, target_root)
        config_path = target_root / "config" / "config.json"
        config_path.write_text("{", encoding="utf-8")
        original = config_path.read_bytes()
        with self.assertRaises(PreflightIsolationError):
            rewrite_sandbox_references(
                target_root,
                {str(self.source_root): str(target_root)},
                [],
            )
        self.assertEqual(config_path.read_bytes(), original)
        self.assertEqual(list(config_path.parent.glob("*.tmp")), [])

        config_path.write_text(
            json.dumps(
                {"projects": {"main": {"path": str(self.source_root)}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        original = config_path.read_bytes()
        with (
            patch.object(Path, "replace", side_effect=OSError("disk full")),
            self.assertRaises(PreflightIsolationError),
        ):
            rewrite_sandbox_references(
                target_root,
                {str(self.source_root): str(target_root)},
                [],
            )
        self.assertEqual(config_path.read_bytes(), original)
        self.assertEqual(list(config_path.parent.glob("*.tmp")), [])

    def test_decoded_config_validator_catches_unmigrated_references(self):
        old_root = r"C:\Users\张三\资料 库\source"
        with self.assertRaises(PreflightIsolationError):
            preflight_module.assert_config_no_references(
                {"unknown": {"nested": old_root + r"\项目"}}, [old_root]
            )
        preflight_module.assert_config_no_references(
            {"unknown": r"C:\Users\张三\资料 库\source-copy"}, [old_root]
        )
        with self.assertRaises(PreflightIsolationError):
            preflight_module.assert_config_no_references(
                {old_root + r"\项目": "value"}, [old_root]
            )
        with self.assertRaises(PreflightIsolationError):
            preflight_module.assert_config_no_references(
                {"provider": "http://127.0.0.1:4321/v1"}, ["127.0.0.1:4321"]
            )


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
        return self._plan_at(self.sandbox_root, mode)

    def _plan_at(self, root, mode="isolated", fixture=None):
        sandbox = PreflightSandbox.for_root(root).ensure()
        engines, users, owner_ids = engine_preflight._build_plans(
            sandbox, mode, "sqlite", {}
        )
        return engine_preflight._SandboxPlan(
            root=sandbox.root,
            sandbox=sandbox,
            mode=mode,
            database="sqlite",
            engines=engines,
            users=users,
            owner_ids=owner_ids,
            fixture=fixture or self.fixture,
        )

    async def test_reindex_worker_receives_sandbox_users_dir(self):
        worker = self.root / "record_worker.py"
        worker.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "request = json.load(sys.stdin)\n"
            "Path('call.json').write_text(json.dumps([sys.argv[1:], request]), "
            "encoding='utf-8')\n",
            encoding="utf-8",
        )
        for mode in ("isolated", "shared"):
            with self.subTest(mode=mode):
                plan = self._plan_at(self.root / mode, mode)
                engine = plan.engines[0]
                project = engine.projects[0]
                with patch.object(engine_preflight, "_WORKER", worker):
                    await engine_preflight._reindex_project(
                        plan, Path(sys.executable), engine, project
                    )
                args, request = json.loads(
                    (plan.sandbox.root / "call.json").read_text(encoding="utf-8")
                )
                self.assertEqual(args, [str(plan.sandbox.root / "users")])
                self.assertEqual(
                    request,
                    {"action": "index", "project": project.engine_name, "full": True},
                )

    def _copied_plan(self, source_plan, root, fixture):
        sandbox = PreflightSandbox.for_root(root).ensure()
        engines = engine_preflight._rebuild_copied_plans(
            sandbox, source_plan, {}, "sqlite"
        )
        return engine_preflight._SandboxPlan(
            root=sandbox.root,
            sandbox=sandbox,
            mode=source_plan.mode,
            database="sqlite",
            engines=engines,
            users={
                label: sandbox.user(owner_id)
                for label, owner_id in source_plan.owner_ids.items()
            },
            owner_ids=dict(source_plan.owner_ids),
            fixture=fixture,
        )

    def _replacement_map(self, source_plan, candidate_root, candidate_fixture):
        replacements = {str(source_plan.root): str(candidate_root)}
        if source_plan.fixture.port:
            replacements[f"127.0.0.1:{source_plan.fixture.port}"] = (
                f"127.0.0.1:{candidate_fixture.port}"
            )
        replacements[source_plan.fixture.url] = candidate_fixture.url
        return replacements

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

    async def test_shared_candidate_copy_rewrites_every_project_and_keeps_main_empty(
        self,
    ):
        source_root = self.root / "shared-source"
        source_plan = self._plan_at(source_root, mode="shared")
        await engine_preflight._configure_sandbox(
            source_plan, engine_preflight.FeatureProfile()
        )
        source_manifest = sandbox_manifest(source_plan.root)
        source_config = await engine_preflight._read_config(source_plan.engines[0])
        source_entries = source_config["projects"]

        candidate_root = self.root / "shared-candidate"
        copy_sandbox_tree(source_plan.root, candidate_root)
        candidate_fixture = FixtureProvider().start()
        self.addCleanup(candidate_fixture.stop)
        candidate_plan = self._copied_plan(
            source_plan, candidate_root, candidate_fixture
        )
        candidate_config_path = candidate_plan.engines[0].storage.config_file
        rewrite_sandbox_references(
            candidate_root,
            self._replacement_map(
                source_plan, candidate_root.resolve(), candidate_fixture
            ),
            [],
            [candidate_config_path],
        )
        candidate_config = await engine_preflight._read_config(
            candidate_plan.engines[0]
        )
        engine_preflight._verify_config_data(
            candidate_plan, candidate_plan.engines[0], candidate_config
        )
        self.assertEqual(len(candidate_config["projects"]), len(source_entries))
        expected = engine_preflight._expected_entries(
            candidate_plan, candidate_plan.engines[0]
        )
        entries = candidate_config["projects"]
        self.assertEqual(entries["main"]["path"], str(expected["main"]))
        self.assertEqual(
            {value["path"] for value in entries.values()},
            {str(path) for path in expected.values()},
        )
        same_name_roots = {
            entries[name]["path"]
            for name in entries
            if name != "main" and entries[name]["path"].endswith("个人知识库")
        }
        self.assertEqual(len(same_name_roots), 2)
        self.assertEqual(list(candidate_plan.engines[0].main_root.iterdir()), [])
        self.assertEqual(sandbox_manifest(source_plan.root), source_manifest)

    async def test_validator_rejects_an_unrewritten_copied_config(self):
        source_root = self.root / "unmigrated-source"
        source_plan = self._plan_at(source_root, mode="isolated")
        await engine_preflight._configure_sandbox(
            source_plan, engine_preflight.FeatureProfile()
        )
        candidate_root = self.root / "unmigrated-candidate"
        copy_sandbox_tree(source_plan.root, candidate_root)
        candidate_fixture = FixtureProvider().start()
        self.addCleanup(candidate_fixture.stop)
        candidate_plan = self._copied_plan(
            source_plan, candidate_root, candidate_fixture
        )
        candidate_python = candidate_root / "python"
        candidate_python.write_text("", encoding="utf-8")
        candidate = packages.CandidateEnvironment(
            environment_id=str(uuid4()),
            root=candidate_root,
            python=candidate_python,
            version="1.1.0",
        )
        service = engine_preflight.EnginePreflightService(
            self.root, mode="isolated", database="sqlite"
        )
        with self.assertRaises(engine_preflight._CapabilityError) as caught:
            await service._verify_candidate_isolation(
                candidate_plan, source_plan, candidate
            )
        self.assertEqual(caught.exception.code, "config_projects_mismatch")

    async def test_validator_checks_expected_urls_ports_and_cache_dir(self):
        plan = self._plan()
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile()
        )
        engine = plan.engines[0]
        config = await engine_preflight._read_config(engine)
        for key, value, code in (
            (
                "semantic_embedding_api_base",
                "http://127.0.0.1:1/v1",
                "config_embedding_api_base_mismatch",
            ),
            (
                "reranker_api_base",
                "http://127.0.0.1:1/v1",
                "config_reranker_api_base_mismatch",
            ),
            (
                "semantic_embedding_cache_dir",
                str(self.root / "outside-cache"),
                "config_cache_dir_mismatch",
            ),
        ):
            with self.subTest(key=key):
                mutated = dict(config)
                mutated[key] = value
                with self.assertRaises(engine_preflight._CapabilityError) as caught:
                    engine_preflight._verify_config_data(plan, engine, mutated)
                self.assertEqual(caught.exception.code, code)
        entries = dict(config["projects"])
        name = next(iter(entries))
        entries[name] = {
            "path": str(self.root / "outside-sandbox"),
            "mode": "local",
        }
        mutated = dict(config, projects=entries)
        with self.assertRaises(engine_preflight._CapabilityError) as caught:
            engine_preflight._verify_config_data(plan, engine, mutated)
        self.assertEqual(caught.exception.code, "config_projects_mismatch")

    async def test_reranker_enabled_requires_complete_fixture_configuration(self):
        plan = self._plan()
        await engine_preflight._configure_sandbox(
            plan, engine_preflight.FeatureProfile(reranker_enabled=True)
        )
        engine = plan.engines[0]
        config = await engine_preflight._read_config(engine)
        engine_preflight._verify_config_data(plan, engine, config)
        for key in (
            "reranker_provider",
            "reranker_model",
            "reranker_api_base",
            "reranker_api_key",
            "reranker_timeout",
            "reranker_candidates",
        ):
            with self.subTest(missing=key):
                mutated = dict(config)
                mutated.pop(key, None)
                with self.assertRaises(engine_preflight._CapabilityError):
                    engine_preflight._verify_config_data(plan, engine, mutated)
        for updates in (
            {"reranker_provider": ""},
            {"reranker_model": ""},
            {"reranker_api_key": ""},
            {"reranker_api_base": "http://127.0.0.1:1/v1"},
            {"reranker_timeout": 0},
            {"reranker_candidates": True},
            {"reranker_enabled": "yes"},
        ):
            with self.subTest(updates=updates):
                mutated = dict(config, **updates)
                with self.assertRaises(engine_preflight._CapabilityError):
                    engine_preflight._verify_config_data(plan, engine, mutated)

    async def test_reranker_profile_and_config_switch_must_agree(self):
        enabled_profile = engine_preflight.FeatureProfile(reranker_enabled=True)
        enabled_plan = self._plan_at(self.root / "profile-enabled", mode="isolated")
        await engine_preflight._configure_sandbox(enabled_plan, enabled_profile)
        enabled_engine = enabled_plan.engines[0]
        enabled_config = await engine_preflight._read_config(enabled_engine)
        engine_preflight._verify_config_data(
            enabled_plan, enabled_engine, enabled_config, enabled_profile
        )
        for mutated in (
            dict(enabled_config, reranker_enabled=False),
            {
                key: value
                for key, value in enabled_config.items()
                if key != "reranker_enabled"
            },
            {
                key: value
                for key, value in enabled_config.items()
                if not key.startswith("reranker_")
            },
        ):
            with self.assertRaises(engine_preflight._CapabilityError):
                engine_preflight._verify_config_data(
                    enabled_plan, enabled_engine, mutated, enabled_profile
                )

        disabled_profile = engine_preflight.FeatureProfile(reranker_enabled=False)
        disabled_plan = self._plan_at(self.root / "profile-disabled", mode="isolated")
        await engine_preflight._configure_sandbox(disabled_plan, disabled_profile)
        disabled_engine = disabled_plan.engines[0]
        disabled_config = await engine_preflight._read_config(disabled_engine)
        engine_preflight._verify_config_data(
            disabled_plan, disabled_engine, disabled_config, disabled_profile
        )
        accepted = [
            {
                key: value
                for key, value in disabled_config.items()
                if key != "reranker_enabled"
            },
            dict(disabled_config, reranker_enabled=None),
            {
                key: value
                for key, value in disabled_config.items()
                if key != "reranker_api_base"
            },
            dict(
                disabled_config,
                reranker_api_base=f"{disabled_plan.fixture.url}/v1",
            ),
        ]
        for mutated in accepted:
            engine_preflight._verify_config_data(
                disabled_plan, disabled_engine, mutated, disabled_profile
            )
        rejected = [
            dict(disabled_config, reranker_enabled=True),
            dict(
                disabled_config,
                reranker_api_base="http://127.0.0.1:1/v1",
            ),
        ]
        for mutated in rejected:
            with self.assertRaises(engine_preflight._CapabilityError):
                engine_preflight._verify_config_data(
                    disabled_plan, disabled_engine, mutated, disabled_profile
                )

    async def test_candidate_creation_failure_keeps_pointer_and_removes_sandbox(
        self,
    ):
        source_root = self.root / "failure-source"
        source_plan = self._plan_at(source_root, mode="isolated")
        await engine_preflight._configure_sandbox(
            source_plan, engine_preflight.FeatureProfile()
        )
        source_config = source_plan.engines[0].storage.config_file
        source_config.write_text("{", encoding="utf-8")
        candidate_root = self.root / "failure-candidate"
        candidate_python = self.root / "failure-python"
        candidate_python.write_text("", encoding="utf-8")
        candidate = packages.CandidateEnvironment(
            environment_id=str(uuid4()),
            root=candidate_root,
            python=candidate_python,
            version="1.1.0",
        )
        service = engine_preflight.EnginePreflightService(
            self.root, mode="isolated", database="sqlite"
        )
        layout = RuntimeEnvironments.for_root(self.root)
        with (
            patch.object(
                engine_preflight.tempfile,
                "mkdtemp",
                return_value=str(candidate_root),
            ),
            self.assertRaises(PreflightIsolationError),
        ):
            await service._create_candidate_sandbox(
                "isolated",
                "sqlite",
                candidate,
                source_root=source_plan.root,
                source_plan=source_plan,
                postgres_admin=None,
                created_pg_databases=[],
            )
        self.assertFalse(candidate_root.exists())
        self.assertFalse(layout.pointer_file.exists())
        self.assertFalse(layout.compatibility_file.exists())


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
