"""Storage naming, path objects and directory safety checks."""

import asyncio
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from memora.domain.projects import (
    agent_project_name,
    directory_key,
    validate_agent_name,
    validate_directory_name,
    validate_project_name,
)
from memora.infrastructure.project_storage import (
    ProjectDirectoryMissing,
    SharedEngineStorage,
    StorageConflict,
    StoragePathViolation,
    UserStorage,
    create_project_directory,
    ensure_user_layout,
    resolve_project_root,
    validate_path_length,
)

PROJECT_NAME = "个人知识库"


class ProjectNamingTests(unittest.TestCase):
    def test_unicode_and_whitespace_normalization(self):
        composed = validate_project_name("Café")
        decomposed = validate_project_name("Café")
        self.assertEqual(composed, decomposed)
        self.assertEqual(directory_key(composed), directory_key(decomposed))
        self.assertEqual(validate_project_name("  工作   资料"), "工作 资料")
        self.assertEqual(validate_project_name("个人知识库"), "个人知识库")
        for value in ("  工作\t资料", "工作资料 ", "工作\t资料"):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                validate_project_name(value)
        self.assertEqual(directory_key("Alpha"), directory_key("alpha"))
        self.assertEqual(directory_key("Work"), directory_key("work"))
        self.assertEqual(
            validate_directory_name("个人知识库"),
            "个人知识库",
        )
        with self.assertRaises(ValueError):
            validate_directory_name("Café")
        with self.assertRaises(ValueError):
            validate_directory_name("Work ")

    def test_rejects_unsafe_and_reserved_names(self):
        invalid = [
            "",
            "   ",
            ".",
            "..",
            "a/b",
            "a\\b",
            "/absolute",
            "\\absolute",
            "C:drive",
            "bad<name",
            "bad>name",
            'bad"name',
            "bad|name",
            "bad?name",
            "bad*name",
            "nul\x00byte",
            "line\nbreak",
            "tab\tname",
            "zero​width",
            "trailing.",
            "trailing ",
            "CON",
            "con.txt",
            "PRN.md",
            "AUX",
            "NUL.tar.gz",
            "COM1",
            "com9.log",
            "LPT9",
            "lpt1.txt",
            "a" * 65,
        ]
        for value in invalid:
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                validate_project_name(value)

    def test_display_name_limit_and_agent_prefix(self):
        self.assertEqual(validate_project_name("a" * 64), "a" * 64)
        self.assertEqual(validate_agent_name("  研究  助手"), "研究 助手")
        full = agent_project_name("研究助手")
        self.assertEqual(full, "Agent · 研究助手")
        self.assertEqual(validate_directory_name(full), full)
        with self.assertRaises(ValueError):
            agent_project_name("a" * 57)
        with self.assertRaises(ValueError):
            agent_project_name("CON")
        with self.assertRaises(ValueError):
            agent_project_name("bad/name")
        # The full prefixed name must not be passed through the ordinary regex.
        self.assertEqual(agent_project_name("a" * 56), "Agent · " + "a" * 56)

    def test_path_length_limit(self):
        validate_path_length(Path("a" * 100))
        with self.assertRaises(StoragePathViolation):
            validate_path_length(Path("x" * 2049))


class ProjectStorageTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.owner = str(uuid4())
        self.storage = UserStorage.for_owner(self.root, self.owner)

    def test_explicit_layout_paths(self):
        home = self.root / "users" / self.owner
        self.assertEqual(self.storage.home, home)
        self.assertEqual(self.storage.config_dir, home / "config")
        self.assertEqual(
            self.storage.basic_memory_dir, home / "config" / "basic-memory"
        )
        self.assertEqual(
            self.storage.config_file,
            home / "config" / "basic-memory" / "config.json",
        )
        self.assertEqual(
            self.storage.database,
            home / "config" / "basic-memory" / "memory.db",
        )
        project_id = str(uuid4())
        self.assertEqual(
            self.storage.history_dir(project_id),
            home / "config" / "memora" / "history" / project_id,
        )
        self.assertEqual(self.storage.logs_dir, home / "config" / "memora" / "logs")
        self.assertEqual(
            self.storage.snapshot_file,
            home / "config" / "memora" / "runtime" / "vector-job.json",
        )
        self.assertEqual(self.storage.engine_start_dir, self.storage.basic_memory_dir)
        self.assertEqual(
            self.storage.project_root("个人知识库"),
            home / "project" / "个人知识库",
        )
        shared = SharedEngineStorage.for_root(self.root)
        self.assertEqual(shared.root, self.root / "shared-engine")
        self.assertEqual(shared.config_file, shared.root / "config" / "config.json")
        self.assertEqual(shared.database, shared.root / "config" / "memory.db")
        self.assertEqual(shared.main_root, shared.root / "notes")
        self.assertEqual(shared.engine_start_dir, shared.config_dir)
        self.assertEqual(shared.basic_memory_dir, shared.config_dir)
        self.assertEqual(shared.placeholder_dir, shared.root / "config" / "empty")

    def test_engine_reads_the_config_the_platform_publishes(self):
        """The engine's config directory must be the platform's config directory."""
        from memora.manager import workspace_environment

        self.assertEqual(
            workspace_environment(self.storage)["BASIC_MEMORY_CONFIG_DIR"],
            str(self.storage.basic_memory_dir),
        )
        shared = SharedEngineStorage.for_root(self.root)
        self.assertEqual(
            workspace_environment(shared)["BASIC_MEMORY_CONFIG_DIR"],
            str(shared.config_dir),
        )
        self.assertEqual(
            Path(workspace_environment(self.storage)["BASIC_MEMORY_CONFIG_DIR"]),
            self.storage.config_file.parent,
        )

    def test_workspace_data_dir_must_match_owner(self):
        home = self.storage.home
        self.assertEqual(
            UserStorage.for_workspace(self.root, self.owner, str(home)).home, home
        )
        other = str(uuid4())
        for value in (
            str(self.root / "users" / other),
            str(home / "notes"),
            str(self.root / "users"),
            str(self.root / "project"),
            str(home / ".." / other),
            "relative/path",
        ):
            with self.subTest(value=value), self.assertRaises(StoragePathViolation):
                UserStorage.for_workspace(self.root, self.owner, value)

    def test_create_exclusive_and_occupied_collision(self):
        first = create_project_directory(self.storage, "个人知识库")
        self.assertEqual(first, self.storage.project_root("个人知识库"))
        self.assertTrue(first.is_dir())
        with self.assertRaises(StorageConflict):
            create_project_directory(self.storage, "个人知识库")
        # Existing empty directory is never silently claimed, even by case variant.
        (first / "empty").mkdir()
        with self.assertRaises(StorageConflict):
            create_project_directory(self.storage, "个人知识库")
        lower = self.storage.project_root("Work")
        create_project_directory(self.storage, "Work")
        with self.assertRaises(StorageConflict):
            create_project_directory(self.storage, "work")
        self.assertEqual(lower.name, "Work")

    def test_create_concurrency_only_one_claim(self):
        def attempt(_: int) -> bool:
            try:
                create_project_directory(self.storage, "并发资料")
                return True
            except StorageConflict:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(
            [item.name for item in self.storage.project_root_dir.iterdir()],
            ["并发资料"],
        )

    def test_resolve_rejects_tampering_and_does_not_recreate(self):
        project_id = str(uuid4())
        name = "工作资料"
        root = create_project_directory(self.storage, name)
        key = directory_key(name)

        def resolve(**changes):
            values = {
                "project_id": project_id,
                "directory_name": name,
                "directory_key": key,
                "root_path": str(root),
            }
            values.update(changes)
            return resolve_project_root(self.storage, **values)

        self.assertEqual(resolve(), root)
        other = create_project_directory(self.storage, "其他")
        for changes in (
            {"root_path": str(other)},
            {"root_path": str(self.storage.home / "project")},
            {"root_path": str(self.storage.home / "notes")},
            {"root_path": str(self.storage.home / "projects" / project_id)},
            {"root_path": str(root / ".." / "其他")},
            {"directory_key": directory_key("other")},
            {"directory_name": "其他"},
        ):
            with self.subTest(changes=changes), self.assertRaises(StoragePathViolation):
                resolve(**changes)
        with self.assertRaises(ProjectDirectoryMissing):
            resolve(
                directory_name="缺失目录",
                directory_key=directory_key("缺失目录"),
                root_path=str(self.storage.project_root("缺失目录")),
            )
        self.assertFalse(self.storage.project_root("缺失目录").exists())

    def test_external_case_change_cannot_open_the_previous_spelling(self):
        root = create_project_directory(self.storage, "Reports")
        root.rename(root.with_name("temporary")).rename(root.with_name("REPORTS"))
        with self.assertRaises(ProjectDirectoryMissing):
            resolve_project_root(
                self.storage,
                project_id=str(uuid4()),
                directory_name="Reports",
                directory_key=directory_key("Reports"),
                root_path=str(root),
            )

    def test_rejects_symlink_or_junction_escape(self):
        project_id = str(uuid4())
        name = "链接项目"
        create_project_directory(self.storage, name)
        target = self.root / "outside"
        target.mkdir()
        linked = self.storage.project_root("链接目标")
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(linked), str(target)],
                    check=True,
                    capture_output=True,
                )
            else:
                linked.symlink_to(target, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("Junction or symlink creation is unavailable")
        self.addCleanup(
            lambda: (
                subprocess.run(
                    ["cmd", "/c", "rmdir", str(linked)],
                    capture_output=True,
                    check=False,
                )
                if os.name == "nt"
                else linked.unlink(missing_ok=True)
            )
        )
        with self.assertRaises(StoragePathViolation):
            resolve_project_root(
                self.storage,
                project_id=project_id,
                directory_name="链接目标",
                directory_key=directory_key("链接目标"),
                root_path=str(linked),
            )

    def test_symlinked_project_base_rejected(self):
        self.storage.home.mkdir(parents=True)
        self.storage.home.joinpath("project").write_text("not a dir", "utf8")
        with self.assertRaises(StoragePathViolation):
            create_project_directory(self.storage, "项目")

    def test_unmanaged_project_directories_are_reported_not_claimed(self):
        from memora.infrastructure.project_storage import (
            unmanaged_project_directories,
        )

        create_project_directory(self.storage, "已登记")
        leftover = self.storage.project_root_dir / "崩溃遗留"
        leftover.mkdir()
        (leftover / "note.md").write_text("data", "utf8")
        self.assertEqual(
            unmanaged_project_directories(self.storage, {"已登记"}), ["崩溃遗留"]
        )
        # Reporting is read-only: the leftover and its contents stay untouched.
        self.assertEqual((leftover / "note.md").read_text("utf8"), "data")
        self.assertEqual(
            unmanaged_project_directories(self.storage, {"已登记", "崩溃遗留"}), []
        )
        # A stray file is reported too, never silently ignored.
        (self.storage.project_root_dir / "stray.txt").write_text("x", "utf8")
        self.assertEqual(
            unmanaged_project_directories(self.storage, {"已登记", "崩溃遗留"}),
            ["stray.txt"],
        )


class EnginePathTests(unittest.TestCase):
    """Snapshot and log parents are validated before any engine-owned write."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()

    def _shared(self) -> SharedEngineStorage:
        from memora.infrastructure.project_storage import ensure_shared_layout

        storage = SharedEngineStorage.for_root(self.root)
        ensure_shared_layout(storage)
        return storage

    def _link_directory(self, link: Path, target: Path) -> None:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                    check=True,
                    capture_output=True,
                )
            else:
                link.symlink_to(target, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("Junction or symlink creation is unavailable")

    def test_snapshot_parent_is_created_before_the_first_write(self):
        from memora.infrastructure.index_jobs import IndexJob, _last, _save

        shared = self._shared()
        self.assertFalse(shared.runtime_dir.exists())
        job = IndexJob(full=False)
        _save(shared.snapshot_file, job, shared.data_root)
        self.assertTrue(shared.runtime_dir.is_dir())
        self.assertEqual(_last(shared.snapshot_file, root=shared.data_root).id, job.id)
        if os.name != "nt":
            self.assertEqual(shared.runtime_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(shared.snapshot_file.stat().st_mode & 0o777, 0o600)

    def test_linked_snapshot_parent_never_receives_a_write(self):
        from memora.infrastructure.index_jobs import IndexJob, _save

        shared = self._shared()
        outside = self.root / "outside"
        outside.mkdir()
        self._link_directory(shared.root / "runtime", outside)
        with self.assertRaises(OSError):
            _save(shared.snapshot_file, IndexJob(full=False), shared.data_root)
        self.assertEqual(list(outside.iterdir()), [])

    def test_linked_log_file_is_rejected_before_starting_the_engine(self):
        from memora.infrastructure.project_storage import prepare_engine_paths

        shared = self._shared()
        shared.logs_dir.mkdir()
        outside = self.root / "outside.log"
        outside.write_text("untouched", "utf8")
        try:
            shared.log_file.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("File symlink creation is unavailable")
        with self.assertRaises(StoragePathViolation):
            prepare_engine_paths(shared)
        self.assertEqual(outside.read_text("utf8"), "untouched")

    def test_log_name_occupied_by_a_directory_is_rejected(self):
        from memora.infrastructure.project_storage import prepare_engine_paths

        shared = self._shared()
        shared.logs_dir.mkdir()
        shared.log_file.mkdir()
        with self.assertRaises(StoragePathViolation):
            prepare_engine_paths(shared)

    def test_existing_log_file_is_accepted(self):
        from memora.infrastructure.project_storage import prepare_engine_paths

        shared = self._shared()
        shared.logs_dir.mkdir()
        shared.log_file.write_text("previous run", "utf8")
        prepare_engine_paths(shared)
        self.assertEqual(shared.log_file.read_text("utf8"), "previous run")


if __name__ == "__main__":
    unittest.main()


class MissingDirectoryIsolationTests(unittest.TestCase):
    """A vanished project directory is never recreated and never blocks others."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.owner = str(uuid4())
        self.storage = UserStorage.for_owner(self.root, self.owner)
        ensure_user_layout(self.storage)

    def test_missing_root_is_not_recreated_by_a_note_write(self):
        from memora.infrastructure.notes.filesystem import (
            MarkdownFileStore,
            NoteNotFound,
        )

        root = create_project_directory(self.storage, PROJECT_NAME)
        root.rmdir()
        store = MarkdownFileStore()
        with self.assertRaises(NoteNotFound):
            asyncio.run(store.create(root, "new.md", "body"))
        self.assertFalse(root.exists())
        with self.assertRaises(NoteNotFound):
            asyncio.run(store.create(root, "deep/nested/new.md", "body"))
        self.assertFalse(root.exists())

    def test_initial_project_refuses_an_unowned_empty_directory(self):
        from memora.infrastructure.project_storage import (
            ensure_initial_project_directory,
        )

        target = self.storage.project_root(PROJECT_NAME)
        target.mkdir(parents=True)
        with self.assertRaises(StorageConflict):
            ensure_initial_project_directory(self.storage, PROJECT_NAME)

    def test_initial_project_resumes_its_own_interrupted_directory(self):
        from memora.infrastructure.project_storage import (
            ensure_initial_project_directory,
        )

        first = ensure_initial_project_directory(self.storage, PROJECT_NAME)
        self.assertTrue(first.is_dir())
        # A retry of the same installation is allowed to resume.
        self.assertEqual(
            ensure_initial_project_directory(self.storage, PROJECT_NAME), first
        )
        (first / "note.md").write_text("kept", "utf8")
        with self.assertRaises(StorageConflict):
            ensure_initial_project_directory(self.storage, PROJECT_NAME)
        self.assertEqual((first / "note.md").read_text("utf8"), "kept")


class WindowsReservedNameTests(unittest.TestCase):
    def test_device_names_with_superscripts_and_trailing_separators(self):
        for value in ("COM¹.txt", "LPT²", "NUL .md", "con .md", "aux...", "PRN  "):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                validate_project_name(value)
        # Ordinary names that merely start with the same letters stay valid.
        for value in ("console", "nullify", "communication"):
            self.assertEqual(validate_project_name(value), value)


class ReplacedRootTests(unittest.TestCase):
    """A root swapped after authorization must never receive another project's write."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)

    def test_junction_swap_cannot_redirect_a_write(self):
        from memora.infrastructure.notes.filesystem import (
            MarkdownFileStore,
            NoteNotFound,
            NotePathInvalid,
        )

        victim = create_project_directory(self.storage, "项目甲")
        other = create_project_directory(self.storage, "项目乙")
        (other / "secret.md").write_text("secret", "utf8")
        target = self.root / "elsewhere"
        target.mkdir()
        victim.rmdir()
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(victim), str(target)],
                    check=True,
                    capture_output=True,
                )
            else:
                victim.symlink_to(target, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("Junction or symlink creation is unavailable")
        self.addCleanup(
            lambda: (
                subprocess.run(
                    ["cmd", "/c", "rmdir", str(victim)],
                    capture_output=True,
                    check=False,
                )
                if os.name == "nt"
                else victim.unlink(missing_ok=True)
            )
        )
        store = MarkdownFileStore()
        with self.assertRaises((NoteNotFound, NotePathInvalid)):
            asyncio.run(store.create(victim, "planted.md", "planted"))
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual((other / "secret.md").read_text("utf8"), "secret")

    def test_replaced_root_path_is_rejected_by_resolution(self):
        from memora.infrastructure.project_storage import resolve_project_root

        name = "项目甲"
        root = create_project_directory(self.storage, name)
        sibling = create_project_directory(self.storage, "项目乙")
        root.rmdir()
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(root), str(sibling)],
                    check=True,
                    capture_output=True,
                )
            else:
                root.symlink_to(sibling, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("Junction or symlink creation is unavailable")
        self.addCleanup(
            lambda: (
                subprocess.run(
                    ["cmd", "/c", "rmdir", str(root)],
                    capture_output=True,
                    check=False,
                )
                if os.name == "nt"
                else root.unlink(missing_ok=True)
            )
        )
        with self.assertRaises(StoragePathViolation):
            resolve_project_root(
                self.storage,
                project_id=str(uuid4()),
                directory_name=name,
                directory_key=directory_key(name),
                root_path=str(root),
            )
