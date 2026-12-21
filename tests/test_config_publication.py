"""Rules that decide what the platform publishes into a Basic Memory config."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from memora.infrastructure.config import (
    ISOLATED_PROJECTS_KEY,
    PLACEHOLDER_PROJECT_NAME,
    WorkspaceConfigStore,
)
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
    ensure_shared_layout,
    ensure_user_layout,
)
from memora.infrastructure.runtime.layout import shared_name


class _Project:
    """A platform project as the configuration store needs it."""

    def __init__(
        self,
        project_id: str,
        root_path: str,
        memory_project_name: str,
        *,
        state: str = "active",
        is_default: bool = False,
    ) -> None:
        self.id = project_id
        self.state = state
        self.root_path = root_path
        self.memory_project_name = memory_project_name
        self.is_default = is_default


class ConfigPublicationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.store = WorkspaceConfigStore()

    def _project_root(self, name: str) -> Path:
        root = self.storage.project_root(name)
        root.mkdir(parents=True, exist_ok=True)
        return root

    async def _write_config(self, config: dict[str, object]) -> None:
        self.storage.config_file.write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8"
        )

    async def test_unknown_entry_is_isolated_and_never_published(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        await self._write_config(
            {
                "projects": {
                    "main": {
                        "path": str(self.storage.placeholder_dir),
                        "mode": "local",
                    },
                    "rogue": {"path": str(outside), "mode": "local"},
                },
                "default_project": "rogue",
            }
        )
        root = self._project_root("工作资料")
        await self.store.sync_project_registry(
            self.storage, [_Project(str(uuid4()), str(root), "p_one")]
        )
        config = await self.store.read(self.storage)
        projects = config["projects"]
        self.assertNotIn("rogue", projects)
        self.assertNotIn(str(outside), json.dumps(projects, ensure_ascii=False))
        # The isolated entry is kept for the operator, outside the BM map.
        self.assertIn("rogue", config[ISOLATED_PROJECTS_KEY])
        self.assertNotEqual(config["default_project"], "rogue")

    async def test_managed_entry_keeps_unmanaged_fields_and_replaces_path(self) -> None:
        root = self._project_root("工作资料")
        stale = self.root / "stale"
        stale.mkdir()
        await self._write_config(
            {
                "projects": {
                    "p_one": {
                        "path": str(stale),
                        "mode": "local",
                        "serve_skills": True,
                        "bisync_initialized": True,
                    }
                }
            }
        )
        await self.store.sync_project_registry(
            self.storage, [_Project(str(uuid4()), str(root), "p_one")]
        )
        config = await self.store.read(self.storage)
        entry = config["projects"]["p_one"]
        self.assertEqual(entry["path"], str(root.resolve()))
        self.assertEqual(entry["mode"], "local")
        self.assertTrue(entry["serve_skills"])
        self.assertTrue(entry["bisync_initialized"])

    async def test_archived_project_is_removed_and_stale_default_is_dropped(
        self,
    ) -> None:
        root = self._project_root("工作资料")
        await self._write_config(
            {
                "projects": {"p_old": {"path": str(root), "mode": "local"}},
                "default_project": "p_old",
            }
        )
        await self.store.sync_project_registry(
            self.storage,
            [_Project(str(uuid4()), str(root), "p_old", state="deleted")],
        )
        config = await self.store.read(self.storage)
        self.assertNotIn("p_old", config["projects"])
        # The default never points at an archived project.
        self.assertNotEqual(config["default_project"], "p_old")
        self.assertEqual(config["default_project"], PLACEHOLDER_PROJECT_NAME)

    async def test_placeholder_never_points_at_an_archived_project(self) -> None:
        root = self._project_root("个人知识库")
        await self._write_config(
            {"projects": {"main": {"path": str(root), "mode": "local"}}}
        )
        await self.store.sync_project_registry(
            self.storage,
            [_Project(str(uuid4()), str(root), "main", state="deleted")],
        )
        config = await self.store.read(self.storage)
        projects = config["projects"]
        self.assertEqual(list(projects), [PLACEHOLDER_PROJECT_NAME])
        self.assertEqual(
            projects[PLACEHOLDER_PROJECT_NAME]["path"],
            str(self.storage.placeholder_dir.resolve()),
        )
        # The archived directory is never registered again.
        self.assertNotIn(str(root), json.dumps(projects, ensure_ascii=False))

    async def test_unknown_top_level_settings_survive_publication(self) -> None:
        root = self._project_root("工作资料")
        await self._write_config(
            {"log_level": "DEBUG", "custom": {"kept": True}, "projects": {}}
        )
        await self.store.sync_project_registry(
            self.storage, [_Project(str(uuid4()), str(root), "p_one")]
        )
        config = await self.store.read(self.storage)
        self.assertEqual(config["log_level"], "DEBUG")
        self.assertEqual(config["custom"], {"kept": True})

    async def test_shared_rebuild_uses_active_projects_and_empty_main(self) -> None:
        shared = SharedEngineStorage.for_root(self.root)
        ensure_shared_layout(shared)
        active = _Project(str(uuid4()), str(self.root / "users"), "ignored")
        archived = _Project(str(uuid4()), str(self.root / "users"), "ignored")
        archived.state = "deleted"
        await self.store.sync_project_registry(
            shared,
            [active, archived],
            shared=True,
            reset=True,
            main_root=shared.main_root,
        )
        config = await self.store.read(shared)
        projects = config["projects"]
        self.assertEqual(set(projects), {"main", shared_name(active.id)})
        self.assertEqual(projects["main"]["path"], str(shared.main_root.resolve()))
        self.assertEqual(config["default_project"], "main")
        self.assertNotIn(shared_name(archived.id), projects)


if __name__ == "__main__":
    unittest.main()


class LayoutStabilityTests(unittest.IsolatedAsyncioTestCase):
    """Publishing, switching the default and restarting keep the layout."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.store = WorkspaceConfigStore()

    def _tree(self) -> list[str]:
        return sorted(
            str(path.relative_to(self.storage.home))
            for path in self.storage.home.rglob("*")
        )

    def _project(self, name: str, memory_name: str, **kwargs) -> _Project:
        root = self.storage.project_root(name)
        root.mkdir(parents=True, exist_ok=True)
        return _Project(str(uuid4()), str(root), memory_name, **kwargs)

    async def test_publish_default_switch_and_restart_keep_the_directory_tree(
        self,
    ) -> None:
        first = self._project("个人知识库", "main", is_default=True)
        second = self._project("工作资料", "p_two")
        await self.store.sync_project_registry(self.storage, [first, second])
        before = self._tree()
        self.assertEqual(
            sorted(item.name for item in self.storage.home.iterdir()),
            ["config", "project"],
        )

        # Switching the default republishes the same directories.
        first.is_default = False
        second.is_default = True
        await self.store.sync_project_registry(self.storage, [first, second])
        self.assertEqual(self._tree(), before)

        # A restart republishes without touching the directories either.
        await self.store.sync_project_registry(self.storage, [first, second])
        self.assertEqual(self._tree(), before)

        config = await self.store.read(self.storage)
        self.assertEqual(set(config["projects"]), {"main", "p_two"})
        self.assertEqual(config["default_project"], "p_two")

    async def test_archive_and_restore_keep_the_same_project_directory(self) -> None:
        first = self._project("个人知识库", "main", is_default=True)
        await self.store.sync_project_registry(self.storage, [first])
        before = self._tree()
        root = Path(first.root_path)

        await self.store.sync_project_registry(
            self.storage, [_Project(first.id, first.root_path, "main", state="deleted")]
        )
        archived = await self.store.read(self.storage)
        self.assertNotIn("main", archived["projects"])
        self.assertTrue(await asyncio.to_thread(root.is_dir))
        self.assertEqual(self._tree(), before)

        await self.store.sync_project_registry(
            self.storage, [_Project(first.id, first.root_path, "main")]
        )
        restored = await self.store.read(self.storage)
        self.assertEqual(
            restored["projects"]["main"]["path"],
            str(await asyncio.to_thread(root.resolve)),
        )
        self.assertEqual(self._tree(), before)


class PermalinkKeyTests(unittest.IsolatedAsyncioTestCase):
    """Basic Memory rewrites project keys; the published map must stay stable."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.store = WorkspaceConfigStore()
        self.project_id = str(uuid4())
        self.project_root = self.storage.project_root("工作资料")
        self.project_root.mkdir()

    def _project(self) -> _Project:
        return _Project(self.project_id, str(self.project_root), "ignored")

    async def test_rewritten_key_is_reused_instead_of_published_again(self) -> None:
        shared = SharedEngineStorage.for_root(self.root)
        ensure_shared_layout(shared)
        await self.store.sync_project_registry(
            shared,
            [self._project()],
            shared=True,
            reset=True,
            main_root=shared.main_root,
        )
        published = shared_name(self.project_id)
        self.assertIn(published, (await self.store.read(shared))["projects"])

        # Basic Memory 1.1.0 rewrites "p_<uuid>" to its permalink "p-<uuid>".
        rewritten = published.replace("_", "-")
        config = await self.store.read(shared)
        config["projects"][rewritten] = config["projects"].pop(published)
        shared.config_file.write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8"
        )

        await self.store.sync_project_registry(
            shared,
            [self._project()],
            shared=True,
            main_root=shared.main_root,
        )
        projects = (await self.store.read(shared))["projects"]
        self.assertEqual(set(projects), {"main", rewritten})
        self.assertEqual(projects[rewritten]["path"], str(self.project_root.resolve()))

    async def test_placeholder_name_survives_the_permalink_rewrite(self) -> None:
        await self.store.sync_project_registry(self.storage, [])
        projects = (await self.store.read(self.storage))["projects"]
        self.assertEqual(set(projects), {PLACEHOLDER_PROJECT_NAME})
        # The name is already permalink-safe, so a rewrite can not orphan it.
        self.assertEqual(PLACEHOLDER_PROJECT_NAME, PLACEHOLDER_PROJECT_NAME.lower())
        self.assertNotIn("_", PLACEHOLDER_PROJECT_NAME)


class RegistryIdentityTests(unittest.IsolatedAsyncioTestCase):
    """Root, internal ID and external ID must each be unique in the registry."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.storage = UserStorage.for_owner(self.root, str(uuid4()))
        ensure_user_layout(self.storage)
        self.store = WorkspaceConfigStore()

    async def test_duplicate_external_id_is_rejected(self) -> None:
        from memora.application.projects import (
            ProjectRegistryUnavailable,
            ProjectService,
        )

        first = self.storage.project_root("一")
        second = self.storage.project_root("二")
        first.mkdir()
        second.mkdir()
        await self.store.sync_project_registry(
            self.storage,
            [
                _Project(str(uuid4()), str(first), "p_one"),
                _Project(str(uuid4()), str(second), "p_two"),
            ],
        )
        database = sqlite3.connect(self.storage.database)
        database.executescript(
            "CREATE TABLE project (id INTEGER PRIMARY KEY, external_id TEXT, path TEXT);"
            f"INSERT INTO project VALUES (1, 'same-external', '{first.as_posix()}');"
            f"INSERT INTO project VALUES (2, 'same-external', '{second.as_posix()}');"
        )
        database.close()
        service = ProjectService(None, self.root)
        resolved = {
            str(await asyncio.to_thread(first.resolve)): "same-external",
            str(await asyncio.to_thread(second.resolve)): "same-external",
        }
        with self.assertRaises(ProjectRegistryUnavailable):
            await service._verify_registry(self.storage, resolved)


class SharedRebuildFieldTests(unittest.IsolatedAsyncioTestCase):
    """A shared rebuild replaces the map but keeps each entry's own fields."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.shared = SharedEngineStorage.for_root(self.root)
        ensure_shared_layout(self.shared)
        self.store = WorkspaceConfigStore()

    async def test_reset_keeps_unmanaged_fields_of_existing_entries(self) -> None:
        project_id = str(uuid4())
        root = self.root / "biz"
        root.mkdir()
        self.shared.config_file.write_text(
            json.dumps(
                {
                    "projects": {
                        "main": {
                            "path": str(self.shared.main_root),
                            "mode": "local",
                            "serve_skills": True,
                        },
                        shared_name(project_id): {
                            "path": str(root),
                            "mode": "local",
                            "serve_skills": True,
                            "workspace_id": "ws-1",
                        },
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        await self.store.sync_project_registry(
            self.shared,
            [_Project(project_id, str(root), "ignored")],
            shared=True,
            reset=True,
            main_root=self.shared.main_root,
        )
        projects = (await self.store.read(self.shared))["projects"]
        self.assertTrue(projects["main"]["serve_skills"])
        entry = projects[shared_name(project_id)]
        self.assertTrue(entry["serve_skills"])
        self.assertEqual(entry["workspace_id"], "ws-1")
