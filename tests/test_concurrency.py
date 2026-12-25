"""Concurrency and path-boundary checks for storage services."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from memora.application.projects import (
    ProjectPathViolation,
    ProjectService,
    ProjectStorageMissing,
)
from memora.domain.projects import directory_key
from memora.infrastructure.config import WorkspaceConfigStore
from memora.infrastructure.notes.filesystem import (
    MarkdownFileStore,
    NoteAlreadyExists,
    NoteConflict,
)
from memora.infrastructure.project_storage import (
    UserStorage,
    create_project_directory,
    ensure_user_layout,
)


def compat_engine(root):
    from tests import legacy_engine

    return legacy_engine.compat_engine(Path(root))


PROJECT_NAME = "个人知识库"


class _ConfigProject:
    def __init__(
        self, root_path: str, memory_project_name: str, is_default: bool = False
    ) -> None:
        self.id = memory_project_name
        self.state = "active"
        self.root_path = root_path
        self.memory_project_name = memory_project_name
        self.is_default = is_default


class _StoredProject:
    """A persisted Project as the service's publication path needs it."""

    def __init__(self, root: Path, directory_name: str, is_default: bool) -> None:
        self.id = str(uuid4())
        self.state = "active"
        self.memory_project_name = "main" if is_default else f"p_{self.id}"
        self.root_path = str(root)
        self.directory_name = directory_name
        self.directory_key = directory_key(directory_name)
        self.is_default = is_default


class _ValidationWorkspace:
    def __init__(self, data_dir: str, owner_id: str) -> None:
        self.id = str(uuid4())
        self.data_dir = data_dir
        self.owner_id = owner_id


class _ValidationProject:
    def __init__(
        self,
        root_path: str,
        directory_name: str = PROJECT_NAME,
        memory_project_name: str = "p_test",
    ) -> None:
        self.id = "0123456789abcdef0123456789abcdef"
        self.root_path = root_path
        self.directory_name = directory_name
        self.directory_key = directory_key(directory_name)
        self.memory_project_name = memory_project_name


def _storage(root: Path) -> UserStorage:
    storage = UserStorage.for_owner(root, str(uuid4()))
    ensure_user_layout(storage)
    return storage


class MarkdownConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_publishes_only_complete_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = MarkdownFileStore()
            with self.assertRaises(UnicodeEncodeError):
                await store.create(root, "failed.md", "invalid\ud800")
            self.assertEqual(await asyncio.to_thread(lambda: list(root.iterdir())), [])
            await store.create(root, "ok.md", "first")
            with self.assertRaises(NoteAlreadyExists):
                await store.create(root, "ok.md", "second")
            self.assertEqual(
                await asyncio.to_thread(lambda: [p.name for p in root.iterdir()]),
                ["ok.md"],
            )
            self.assertEqual((await store.read(root, "ok.md")).content, "first")

    async def test_parallel_updates_accept_one_writer_and_conflict_the_other(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "notes"
            root.mkdir(parents=True)
            store = MarkdownFileStore()
            created = await store.create(root, "ideas/first.md", "initial")
            self.assertEqual(created.path, "ideas/first.md")
            snapshot = await store.read(root, "ideas/first.md")

            async def attempt(content: str) -> str:
                try:
                    result = await store.update(
                        root, "ideas/first.md", content, snapshot.sha256
                    )
                    return result.path
                except NoteConflict:
                    return "conflict"

            results = await asyncio.gather(*[attempt("first"), attempt("second")])
            self.assertEqual(sorted(results), ["conflict", "ideas/first.md"])
            final = await store.read(root, "ideas/first.md")
            self.assertIn(final.content, {"first", "second"})


class ConfigConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_config_updates_preserve_both_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            main_root = storage.project_root(PROJECT_NAME)
            store = WorkspaceConfigStore()
            await store.initialize(storage, main_root, {"initial": "yes"})
            await asyncio.gather(
                *[
                    store.update(storage, {"alpha": 1}),
                    store.update(storage, {"beta": 2}),
                ]
            )
            config = await store.read(storage)
            self.assertEqual(config["alpha"], 1)
            self.assertEqual(config["beta"], 2)
            self.assertEqual(config["default_project"], "main")

    async def test_project_registry_sync_does_not_lose_concurrent_setting(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            main_root = storage.project_root(PROJECT_NAME)
            store = WorkspaceConfigStore()
            await store.initialize(storage, main_root, {})
            project_root = storage.project_root("第二个项目")
            project_root.mkdir()
            await asyncio.gather(
                *[
                    store.update(storage, {"kept": "yes"}),
                    store.sync_project_registry(
                        storage,
                        [_ConfigProject(str(project_root), "p_one", is_default=False)],
                    ),
                ]
            )
            config = await store.read(storage)
            self.assertEqual(config["kept"], "yes")
            self.assertIn("p_one", config["projects"])


class ProjectRootValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_root_outside_workspace_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            storage = _storage(base)
            outside = base / "outside"
            outside.mkdir()
            workspace = _ValidationWorkspace(str(storage.home), storage.owner_id)
            project = _ValidationProject(str(outside))
            service = ProjectService(None, base, engine=compat_engine(base))
            with self.assertRaises(ProjectPathViolation):
                await asyncio.to_thread(
                    service._validate_project_root, workspace, project
                )

    async def test_tampered_root_pointing_at_sibling_project_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            storage = _storage(base)
            service = ProjectService(None, base, engine=compat_engine(base))
            workspace = _ValidationWorkspace(str(storage.home), storage.owner_id)
            create_project_directory(storage, PROJECT_NAME)
            sibling = create_project_directory(storage, "另一个项目")
            # Persisted directory fields stay correct but root_path is swapped.
            project = _ValidationProject(str(sibling))
            with self.assertRaises(ProjectPathViolation):
                await asyncio.to_thread(
                    service._validate_project_root, workspace, project
                )

    async def test_missing_registered_directory_is_not_recreated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            storage = _storage(base)
            service = ProjectService(None, base, engine=compat_engine(base))
            workspace = _ValidationWorkspace(str(storage.home), storage.owner_id)
            root = create_project_directory(storage, PROJECT_NAME)
            project = _ValidationProject(str(root))
            root.rmdir()
            with self.assertRaises(ProjectStorageMissing):
                await asyncio.to_thread(
                    service._validate_project_root, workspace, project
                )
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()


class RegistryCoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_maintenance_blocks_other_tasks_and_releases_on_cancel(self):
        with (
            patch(
                "memora.application.projects.shared_engine",
                return_value=True,
            ),
            tempfile.TemporaryDirectory() as root,
        ):
            registry = ProjectService(
                None, Path(root), engine=compat_engine(Path(root))
            )
            entered = asyncio.Event()
            waiting = asyncio.Event()

            async def compete():
                waiting.set()
                async with registry.coordinate():
                    entered.set()

            async with registry.coordinate(), registry.coordinate():
                cancelled = asyncio.create_task(compete())
                await waiting.wait()
                self.assertFalse(entered.is_set())
                cancelled.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await cancelled
                waiting.clear()
                second = asyncio.create_task(compete())
                await waiting.wait()
                self.assertFalse(entered.is_set())
            await asyncio.wait_for(second, 2)
            self.assertTrue(entered.is_set())


class StartupPublicationTests(unittest.IsolatedAsyncioTestCase):
    """Startup republishes the authorized map and isolates unusable projects."""

    async def test_missing_directory_is_skipped_instead_of_aborting_startup(
        self,
    ) -> None:
        with (
            patch(
                "memora.application.projects.shared_engine",
                return_value=False,
            ),
            tempfile.TemporaryDirectory() as temporary,
        ):
            base = Path(temporary)
            storage = _storage(base)
            service = ProjectService(None, base, engine=compat_engine(base))
            workspace = _ValidationWorkspace(str(storage.home), storage.owner_id)
            keep = create_project_directory(storage, PROJECT_NAME)
            gone = create_project_directory(storage, "已移走")
            gone.rmdir()

            published: list[list[object]] = []
            kept = _StoredProject(keep, PROJECT_NAME, True)
            missing = _StoredProject(gone, "已移走", False)

            async def records(owner):
                return [kept, missing]

            async def capture(_storage, projects, **_kwargs):
                published.append(list(projects))

            pending: list[set[str]] = []

            async def mark(workspace_ids):
                pending.append(set(workspace_ids))

            with (
                patch.object(service, "_all_for_workspace", side_effect=records),
                patch.object(service, "_mark_pending", side_effect=mark),
                patch(
                    "tests.legacy_engine.workspace_configs.sync_project_registry",
                    side_effect=capture,
                ),
            ):
                self.assertTrue(await service._publish(workspace))
            self.assertEqual(pending, [{workspace.id}])

            self.assertEqual(len(published), 1)
            self.assertEqual(
                [item.memory_project_name for item in published[0]], ["main"]
            )
            # The missing directory is reported, never recreated.
            self.assertFalse(gone.exists())

    async def test_startup_republishes_even_when_nothing_is_pending(self) -> None:
        with (
            patch(
                "memora.application.projects.shared_engine",
                return_value=False,
            ),
            tempfile.TemporaryDirectory() as temporary,
        ):
            base = Path(temporary)
            storage = _storage(base)
            service = ProjectService(None, base, engine=compat_engine(base))
            workspace = _ValidationWorkspace(str(storage.home), storage.owner_id)
            create_project_directory(storage, PROJECT_NAME)

            async def records(owner):
                return [
                    _ConfigProject(
                        str(storage.project_root(PROJECT_NAME)), "main", True
                    )
                ]

            published = []

            async def capture(_storage, projects, **_kwargs):
                published.append(list(projects))

            async def mark(workspace_ids):
                return None

            with (
                patch.object(
                    service, "maintenance_workspaces", return_value=[workspace]
                ),
                patch.object(service, "_all_for_workspace", side_effect=records),
                patch.object(service, "_mark_pending", side_effect=mark),
                patch(
                    "tests.legacy_engine.workspace_configs.sync_project_registry",
                    side_effect=capture,
                ),
            ):
                await service.prepare_engine()

            self.assertEqual(len(published), 1)


class ModeSwitchTests(unittest.IsolatedAsyncioTestCase):
    """Switching back to independent mode never mixes two users' projects."""

    async def test_independent_publication_is_always_per_workspace(self) -> None:
        with (
            patch(
                "memora.application.projects.shared_engine",
                return_value=False,
            ),
            tempfile.TemporaryDirectory() as temporary,
        ):
            base = Path(temporary)
            first = _storage(base)
            second = _storage(base)
            service = ProjectService(None, base, engine=compat_engine(base))
            workspaces = [
                _ValidationWorkspace(str(first.home), first.owner_id),
                _ValidationWorkspace(str(second.home), second.owner_id),
            ]
            create_project_directory(first, PROJECT_NAME)
            create_project_directory(second, PROJECT_NAME)

            async def records(owner):
                storage = first if owner.owner_id == first.owner_id else second
                return [
                    _StoredProject(
                        storage.project_root(PROJECT_NAME), PROJECT_NAME, True
                    )
                ]

            published: list[tuple[object, list[object]]] = []

            async def capture(storage, projects, **_kwargs):
                published.append((storage, list(projects)))

            with (
                patch.object(service, "_all_for_workspace", side_effect=records),
                patch(
                    "tests.legacy_engine.workspace_configs.sync_project_registry",
                    side_effect=capture,
                ),
            ):
                # The independent path must refuse a multi-workspace call.
                self.assertFalse(await service._publish_all(workspaces, shared=False))
                for workspace in workspaces:
                    self.assertTrue(await service._publish(workspace))

            self.assertEqual(len(published), 2)
            storages = {id(storage) for storage, _ in published}
            self.assertEqual(len(storages), 2)
            for storage, projects in published:
                self.assertEqual(len(projects), 1)
                self.assertEqual(
                    projects[0].root_path,
                    str(Path(storage.home) / "project" / PROJECT_NAME),
                )
