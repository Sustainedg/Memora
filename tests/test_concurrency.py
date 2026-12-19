"""Concurrency and path-boundary checks for storage services."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from basic_memory_platform.application.projects import (
    ProjectPathViolation,
    ProjectService,
)
from basic_memory_platform.infrastructure.config import WorkspaceConfigStore
from basic_memory_platform.infrastructure.notes.filesystem import (
    MarkdownFileStore,
    NoteAlreadyExists,
    NoteConflict,
)


class _ConfigProject:
    def __init__(
        self, root_path: str, memory_project_name: str, is_default: bool = False
    ) -> None:
        self.state = "active"
        self.root_path = root_path
        self.memory_project_name = memory_project_name
        self.is_default = is_default


class _ValidationWorkspace:
    def __init__(self, data_dir: str) -> None:
        self.data_dir = data_dir


class _ValidationProject:
    def __init__(self, root_path: str, memory_project_name: str = "p_test") -> None:
        self.id = "0123456789abcdef0123456789abcdef"
        self.root_path = root_path
        self.memory_project_name = memory_project_name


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
            home = Path(temporary)
            notes = home / "notes"
            store = WorkspaceConfigStore()
            await store.initialize(home, notes, {"initial": "yes"})
            await asyncio.gather(
                *[
                    store.update(home, {"alpha": 1}),
                    store.update(home, {"beta": 2}),
                ]
            )
            config = await store.read(home)
            self.assertEqual(config["alpha"], 1)
            self.assertEqual(config["beta"], 2)
            self.assertEqual(config["default_project"], "main")

    async def test_project_registry_sync_does_not_lose_concurrent_setting(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            notes = home / "notes"
            store = WorkspaceConfigStore()
            await store.initialize(home, notes, {})
            project_root = home / "projects" / "project-one"
            project_root.mkdir(parents=True)
            await asyncio.gather(
                *[
                    store.update(home, {"kept": "yes"}),
                    store.sync_project_registry(
                        home,
                        [_ConfigProject(str(project_root), "p_one", is_default=False)],
                    ),
                ]
            )
            config = await store.read(home)
            self.assertEqual(config["kept"], "yes")
            self.assertIn("p_one", config["projects"])


class ProjectRootValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_root_outside_workspace_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / "home"
            home.mkdir(parents=True)
            outside = base / "outside"
            outside.mkdir()
            workspace = _ValidationWorkspace(str(home))
            project = _ValidationProject(str(outside))
            with self.assertRaises(ProjectPathViolation):
                await asyncio.to_thread(
                    ProjectService._validate_project_root, workspace, project
                )


if __name__ == "__main__":
    unittest.main()


class RegistryCoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_maintenance_blocks_other_tasks_and_releases_on_cancel(self):
        with (
            patch(
                "basic_memory_platform.application.projects.shared_engine",
                return_value=True,
            ),
            tempfile.TemporaryDirectory() as root,
        ):
            registry = ProjectService(None, Path(root))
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
