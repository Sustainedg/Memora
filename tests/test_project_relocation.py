"""B1 relocation contract: isolated storage, database, and synthetic notes only."""

import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from memora.api import projects as project_api
from memora.api.agent_memory import memory_errors
from memora.api.dependencies import Action, project_access
from memora.application.agents import AgentService
from memora.application.overview import knowledge_overview
from memora.application.projects import (
    ProjectNameConflict,
    ProjectNotFound,
    ProjectRegistryUnavailable,
    ProjectRenameBlocked,
    ProjectService,
    ProjectStorageMissing,
    ProjectTargetOccupied,
    ProjectVersionConflict,
)
from memora.infrastructure.config import workspace_configs
from memora.infrastructure.db.models import (
    Agent,
    Base,
    Project,
    ProjectAgentGrant,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.notes.views import registry_key
from memora.infrastructure.project_storage import (
    directory_manifest,
    rename_project_directory,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def path_exists(value: str | Path) -> bool:
    return Path(value).exists()


def path_is_dir(value: str | Path) -> bool:
    return Path(value).is_dir()


def remove_empty_directory(value: str | Path) -> None:
    Path(value).rmdir()


def first_note_text(root: str | Path) -> str:
    return next(Path(root).rglob("笔记.md")).read_text(encoding="utf-8")


def read_text_file(value: str | Path) -> str:
    return Path(value).read_text(encoding="utf-8")


class RelocationBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.owner = str(uuid4())
        self.workspace_id = str(uuid4())
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.home = self.root / "users" / self.owner
        async with self.sessions() as session:
            session.add(
                Workspace(
                    id=self.workspace_id,
                    owner_id=self.owner,
                    data_dir=str(self.home),
                )
            )
            await session.commit()
        self.runtime = AsyncMock(return_value={"running": False})
        self.service = ProjectService(self.sessions, self.root, self.runtime)

    async def workspace(self, workspace_id=None):
        async with self.sessions() as session:
            return await session.get(Workspace, workspace_id or self.workspace_id)

    async def workspace_row(self, workspace_id=None):
        return await self.workspace(workspace_id)

    async def create(self, name="原始项目", workspace=None, request_id=None):
        return await self.service.create(
            workspace or await self.workspace(), name, request_id=request_id
        )

    async def rename(
        self,
        project_id,
        name,
        *,
        move_directory=False,
        expected_version=0,
        request_id=None,
        workspace=None,
        service=None,
    ):
        return await (service or self.service).rename(
            workspace or await self.workspace(),
            project_id,
            name,
            move_directory=move_directory,
            expected_version=expected_version,
            request_id=request_id or str(uuid4()),
        )

    async def project(self, project_id=None):
        return await self.service.get_active(
            await self.workspace(), project_id if project_id else None
        )

    async def project_row(self, project_id):
        async with self.sessions() as session:
            return await session.scalar(select(Project).where(Project.id == project_id))

    async def task(self, request_id):
        async with self.sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask).where(
                    ProjectRenameTask.workspace_id == self.workspace_id,
                    ProjectRenameTask.request_id == request_id,
                )
            )

    async def config_paths(self, workspace=None):
        storage = self.service.storage(workspace or await self.workspace())
        config = await workspace_configs.read(storage)
        entries = config.get("projects")
        if not isinstance(entries, dict):
            return set()
        return {
            registry_key(entry["path"])
            for entry in entries.values()
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
        }

    @staticmethod
    def write_note(project, filename="笔记.md", content="合成笔记"):
        path = Path(project.root_path) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path


class DisplayAndDirectoryRenameTests(RelocationBase):
    async def test_display_name_rename_preserves_identity_storage_and_history(self):
        workspace = await self.workspace()
        project = await self.create()
        note = self.write_note(project)
        history = self.service.user_storage(workspace).history_dir(project.id)
        history.mkdir(parents=True)
        marker = history / "history.json"
        marker.write_text('{"ok": true}', encoding="utf-8")
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id="external-id", permission_version=7)
            )
            await session.commit()
        request_id = str(uuid4())
        renamed = await self.rename(
            project.id, "新显示名", move_directory=False, request_id=request_id
        )
        self.assertEqual(renamed.id, project.id)
        self.assertEqual(renamed.name, "新显示名")
        self.assertEqual(renamed.revision, 1)
        self.assertEqual(renamed.root_path, project.root_path)
        self.assertEqual(renamed.directory_name, project.directory_name)
        self.assertEqual(renamed.memory_project_id, "external-id")
        self.assertEqual(renamed.permission_version, 7)
        self.assertTrue(renamed.is_default)
        self.assertEqual(read_text_file(note), "合成笔记")
        self.assertEqual(read_text_file(marker), '{"ok": true}')
        self.assertTrue(path_is_dir(project.root_path))
        self.assertIn(
            registry_key(project.root_path), await self.config_paths(workspace)
        )
        task = await self.task(request_id)
        self.assertEqual(task.stage, "completed")
        self.assertEqual(task.source_name, "原始项目")
        self.assertEqual(task.target_name, "新显示名")
        self.assertEqual(task.expected_revision, 0)
        self.assertEqual(task.applied_revision, 1)
        self.assertEqual(task.source_directory, project.directory_name)
        self.assertEqual(task.target_directory, project.directory_name)
        self.assertFalse(task.move_directory)

    async def test_duplicate_request_and_stale_version(self):
        project = await self.create()
        request_id = str(uuid4())
        first = await self.rename(project.id, "第一次", request_id=request_id)
        second = await self.rename(project.id, "第一次", request_id=request_id)
        self.assertEqual(first.revision, second.revision)
        self.assertEqual(second.name, "第一次")
        self.assertEqual(second.id, project.id)
        with self.assertRaises(ProjectVersionConflict):
            await self.rename(project.id, "过期", expected_version=0)
        with self.assertRaises(ProjectVersionConflict):
            await self.rename(
                project.id, "不同请求", request_id=request_id, expected_version=0
            )
        current = await self.project(project.id)
        self.assertEqual(current.revision, 1)
        self.assertEqual(current.name, "第一次")

    async def test_directory_move_updates_root_registry_and_preserves_content(self):
        workspace = await self.workspace()
        project = await self.create()
        self.write_note(project, "a.md", "alpha")
        self.write_note(project, "子目录/b.md", "beta")
        source = Path(project.root_path)
        manifest = directory_manifest(source)
        request_id = str(uuid4())
        moved = await self.rename(
            project.id,
            "移动后",
            move_directory=True,
            request_id=request_id,
        )
        target = self.service.user_storage(workspace).project_root("移动后")
        self.assertEqual(moved.id, project.id)
        self.assertEqual(moved.name, "移动后")
        self.assertEqual(moved.revision, 1)
        self.assertEqual(Path(moved.root_path), target)
        self.assertEqual(moved.directory_name, "移动后")
        self.assertIsNone(moved.memory_project_id)
        self.assertFalse(path_exists(source))
        self.assertEqual(directory_manifest(target), manifest)
        self.assertEqual(read_text_file(target / "a.md"), "alpha")
        paths = await self.config_paths(workspace)
        self.assertIn(registry_key(str(target)), paths)
        self.assertNotIn(registry_key(str(source)), paths)
        task = await self.task(request_id)
        self.assertEqual(task.stage, "completed")
        self.assertEqual(task.source_directory, "原始项目")
        self.assertEqual(task.target_directory, "移动后")
        self.assertTrue(task.move_directory)
        self.assertEqual(task.applied_revision, 1)
        self.assertIsNotNone(task.manifest)

    async def test_case_only_directory_move_uses_temporary_intermediate(self):
        project = await self.create("CaseName")
        self.write_note(project)
        before = directory_manifest(Path(project.root_path))
        request_id = str(uuid4())
        moved = await self.rename(
            project.id,
            "casename",
            move_directory=True,
            request_id=request_id,
        )
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        target = storage.project_root("casename")
        task = await self.task(request_id)
        self.assertEqual(Path(moved.root_path), target)
        self.assertEqual(moved.directory_name, "casename")
        self.assertEqual(moved.directory_key, "casename")
        self.assertTrue(task.temporary_directory)
        self.assertNotEqual(task.temporary_directory, "CaseName")
        self.assertFalse(path_exists(storage.project_root(task.temporary_directory)))
        self.assertEqual(directory_manifest(target), before)

    async def test_display_rename_then_same_name_directory_move(self):
        project = await self.create()
        renamed = await self.rename(project.id, "统一名称", expected_version=0)
        self.assertEqual(renamed.revision, 1)
        moved = await self.rename(
            project.id, "统一名称", move_directory=True, expected_version=1
        )
        self.assertEqual(moved.name, "统一名称")
        self.assertEqual(moved.directory_name, "统一名称")
        self.assertEqual(moved.revision, 2)

    async def test_agent_private_rename_keeps_agent_constraints_and_ownership(self):
        agent_project = await self.create("助手", request_id=str(uuid4()))
        # Creating with a request_id alone is an ordinary project.
        self.assertEqual(agent_project.visibility, "user_private")
        agent_request = str(uuid4())
        agent_project = await self.service.create(
            await self.workspace(), "小助手", agent_request=agent_request
        )
        old_root = Path(agent_project.root_path)
        self.assertEqual(agent_project.name, "Agent · 小助手")
        self.assertEqual(agent_project.directory_name, "Agent · 小助手")
        owner_agent = agent_project.owner_agent_id
        renamed = await self.rename(
            agent_project.id,
            "新助手",
            move_directory=False,
            expected_version=0,
        )
        self.assertEqual(renamed.name, "Agent · 新助手")
        self.assertEqual(renamed.directory_name, "Agent · 小助手")
        self.assertEqual(renamed.owner_agent_id, owner_agent)
        self.assertEqual(renamed.visibility, "agent_private")
        self.assertEqual(Path(renamed.root_path), old_root)
        async with self.sessions() as session:
            agent = await session.get(Agent, owner_agent)
            self.assertEqual(agent.name, "新助手")
            self.assertEqual(agent.status, "active")
        moved = await self.rename(
            agent_project.id,
            "新助手",
            move_directory=True,
            expected_version=1,
        )
        self.assertEqual(moved.directory_name, "Agent · 新助手")
        self.assertEqual(moved.owner_agent_id, owner_agent)
        self.assertFalse(path_exists(old_root))
        with self.assertRaises(ValueError):
            await self.rename(
                agent_project.id,
                "../越界",
                move_directory=False,
                expected_version=2,
            )


class StoragePrecheckTests(RelocationBase):
    async def test_missing_original_directory_blocks_move_without_recreating(self):
        project = await self.create()
        source = Path(project.root_path)
        remove_empty_directory(source)
        with self.assertRaises(ProjectStorageMissing):
            await self.rename(
                project.id, "新目录", move_directory=True, expected_version=0
            )
        self.assertFalse(path_exists(source))
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        self.assertFalse(path_exists(storage.project_root("新目录")))
        current = await self.project(project.id)
        self.assertEqual(current.name, "原始项目")
        self.assertEqual(current.revision, 0)
        # Display-only rename does not require or recreate the directory.
        display = await self.rename(
            project.id, "仅显示", move_directory=False, expected_version=0
        )
        self.assertEqual(display.name, "仅显示")
        self.assertFalse(path_exists(source))

    async def test_unknown_or_occupied_target_is_rejected_and_never_claimed(self):
        project = await self.create()
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        unknown = storage.project_root("外部目录")
        unknown.mkdir(parents=True)
        (unknown / "keep.md").write_text("外部内容", encoding="utf-8")
        with self.assertRaises(ProjectTargetOccupied):
            await self.rename(
                project.id, "外部目录", move_directory=True, expected_version=0
            )
        self.assertEqual(read_text_file(unknown / "keep.md"), "外部内容")
        self.assertEqual(await self.task_for_project(project.id), [])
        await self.create("已占用")
        with self.assertRaises((ProjectNameConflict, ProjectTargetOccupied)):
            await self.rename(
                project.id, "已占用", move_directory=True, expected_version=0
            )
        other = await self.create("另一个")
        with self.assertRaises(ProjectTargetOccupied):
            await self.rename(
                project.id, "另一个", move_directory=False, expected_version=0
            )
        self.assertTrue(path_is_dir(other.root_path))
        current = await self.project(project.id)
        self.assertEqual(current.revision, 0)
        self.assertEqual(current.name, "原始项目")
        self.assertTrue(path_is_dir(project.root_path))

    async def task_for_project(self, project_id):
        async with self.sessions() as session:
            return list(
                await session.scalars(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.project_id == project_id
                    )
                )
            )

    async def test_cross_user_project_claim_is_rejected(self):
        project = await self.create()
        other_owner = str(uuid4())
        other_workspace_id = str(uuid4())
        async with self.sessions() as session:
            session.add(
                Workspace(
                    id=other_workspace_id,
                    owner_id=other_owner,
                    data_dir=str(self.root / "users" / other_owner),
                )
            )
            await session.commit()
        other = await self.workspace(other_workspace_id)
        with self.assertRaises(ProjectNotFound):
            await self.rename(
                project.id,
                "抢占",
                move_directory=True,
                expected_version=0,
                workspace=other,
            )
        self.assertTrue(path_is_dir(project.root_path))
        self.assertEqual((await self.project(project.id)).name, "原始项目")


class InterruptionRecoveryTests(RelocationBase):
    async def _bound_project(self):
        project = await self.create("Bound")
        self.write_note(project)
        external = str(uuid4())
        async with self.sessions.begin() as session:
            await session.execute(
                update(Project)
                .where(
                    Project.workspace_id == self.workspace_id, Project.id == project.id
                )
                .values(memory_project_id=external)
            )
        self.runtime.return_value = {"running": True, "url": "http://engine"}
        return project, external

    async def test_reject_stale_external_id_before_move(self):
        project, external = await self._bound_project()
        other = await self.create("Other")
        rows = [(1, external, other.root_path), (2, str(uuid4()), project.root_path)]
        with (
            patch(
                "memora.application.projects.read_project_registry", return_value=rows
            ),
            patch("memora.application.projects.update_project_path") as upstream,
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.rename(project.id, "Moved", move_directory=True)
        upstream.assert_not_awaited()
        self.runtime.assert_not_awaited()
        self.assertEqual((await self.project(project.id)).revision, 0)
        self.assertTrue(path_is_dir(project.root_path))

    async def test_registration_lost_response_reuses_saved_binding_on_restart(self):
        project, external = await self._bound_project()
        target = Path(project.root_path).with_name("Moved")
        rows = [(1, external, project.root_path)]
        req = str(uuid4())

        async def applied_but_timed_out(url, eid, path):
            self.assertEqual((url, eid, path), ("http://engine", external, target))
            rows[0] = (1, external, str(target))
            raise TimeoutError

        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.read_project_registry", return_value=rows
            ),
            patch(
                "memora.application.projects.update_project_path",
                side_effect=applied_but_timed_out,
            ) as move,
            patch("memora.application.projects.sync_registry") as sync,
        ):
            with self.assertRaises(ProjectRegistryUnavailable):
                await self.rename(
                    project.id, "Moved", move_directory=True, request_id=req
                )
            task = await self.task(req)
            self.assertEqual(task.source_memory_project_id, external)
            self.assertEqual(task.stage, "committed")
            sync.assert_not_awaited()
            service = ProjectService(self.sessions, self.root, self.runtime)
            with patch.object(service, "resolve_memory_id", return_value=external):
                await service.recover()
            move.assert_awaited_once()
            sync.assert_awaited_once()
        self.assertEqual((await self.task(req)).stage, "completed")
        self.assertEqual((await self.project(project.id)).memory_project_id, external)

    async def test_sync_retries_binding_before_reconciling_engine_config(self):
        project, external = await self._bound_project()
        rows = [(1, external, project.root_path)]
        req = str(uuid4())
        other_owner = str(uuid4())
        other = Workspace(
            id=str(uuid4()),
            owner_id=other_owner,
            data_dir=str(self.root / "users" / other_owner),
            sync_pending=False,
        )
        async with self.sessions.begin() as session:
            session.add(other)

        async def apply_path(url, eid, path):
            self.assertEqual(eid, external)
            rows[0] = (1, eid, str(path))

        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.read_project_registry", return_value=rows
            ),
            patch(
                "memora.application.projects.update_project_path",
                side_effect=TimeoutError,
            ) as move,
            patch("memora.application.projects.sync_registry") as sync,
            patch.object(self.service, "resolve_memory_id", return_value=external),
        ):
            with self.assertRaises(ProjectRegistryUnavailable):
                await self.rename(
                    project.id, "Moved", move_directory=True, request_id=req
                )
            with patch("memora.application.projects.shared_engine", return_value=True):
                self.assertFalse(await self.service.synchronize(other))
            move.assert_awaited_once()
            self.assertFalse(await self.service.synchronize(await self.workspace()))
            sync.assert_not_awaited()
            self.assertEqual((await self.task(req)).stage, "committed")
            move.side_effect = apply_path
            with patch("memora.manager.runtime_active", return_value=True):
                await self.service.sync_active()
            sync.assert_awaited_once()
        self.assertEqual((await self.task(req)).stage, "completed")
        self.assertEqual((await self.project(project.id)).memory_project_id, external)
        self.assertFalse((await self.workspace()).sync_pending)

    async def test_retry_refuses_binding_now_owned_by_another_project(self):
        project, external = await self._bound_project()
        other = await self.create("Other")
        req = str(uuid4())
        rows = [(1, external, project.root_path)]
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.read_project_registry", return_value=rows
            ),
            patch(
                "memora.application.projects.update_project_path", side_effect=OSError
            ) as move,
            patch("memora.application.projects.sync_registry") as sync,
        ):
            with self.assertRaises(ProjectRegistryUnavailable):
                await self.rename(
                    project.id, "Moved", move_directory=True, request_id=req
                )
            rows[0] = (1, external, other.root_path)
            with self.assertRaises(ProjectRegistryUnavailable):
                await self.rename(
                    project.id, "Moved", move_directory=True, request_id=req
                )
            move.assert_awaited_once()
            sync.assert_not_awaited()
        self.assertEqual((await self.task(req)).stage, "committed")
        self.assertIsNone((await self.project(project.id)).memory_project_id)

    async def test_change_after_directory_moved_blocks_before_commit(self):
        for recreate_source in (True, False):
            with self.subTest(recreate_source=recreate_source):
                await self._assert_late_change_blocked(recreate_source)

    async def _assert_late_change_blocked(self, recreate_source):
        project = await self.create(f"source-{recreate_source}")
        self.write_note(project)
        source = Path(project.root_path)
        target = source.with_name(f"target-{recreate_source}")
        req = str(uuid4())
        set_stage = self.service._set_task_stage

        async def change_after_move(workspace, task_id, stage):
            await set_stage(workspace, task_id, stage)
            if stage == "directory_moved":
                if recreate_source:
                    await asyncio.to_thread(source.mkdir)
                else:
                    await asyncio.to_thread(
                        (target / "late.md").write_text, "external", encoding="utf8"
                    )

        with (
            patch.object(
                self.service, "_set_task_stage", side_effect=change_after_move
            ),
            self.assertRaises(ProjectRenameBlocked),
        ):
            await self.rename(
                project.id, target.name, move_directory=True, request_id=req
            )
        self.assertEqual((await self.task(req)).stage, "blocked")
        self.assertEqual((await self.project(project.id)).revision, 0)
        self.assertNotIn(registry_key(str(target)), await self.config_paths())
        self.assertEqual(read_text_file(target / "笔记.md"), "合成笔记")

    async def test_unsupported_rename_rejects_identical_copy_of_source(self):
        from memora.infrastructure.project_storage import StorageCapabilityUnavailable

        project = await self.create("Original")
        self.write_note(project)
        source = Path(project.root_path)
        req = str(uuid4())

        def replace_before_failure(*args, **kwargs):
            original = source.rename(source.with_name("Backup"))
            shutil.copytree(original, source)
            raise StorageCapabilityUnavailable

        with (
            patch(
                "memora.infrastructure.project_storage._exclusive_rename",
                side_effect=replace_before_failure,
            ),
            self.assertRaises(ProjectRenameBlocked),
        ):
            await self.rename(project.id, "New", move_directory=True, request_id=req)
        self.assertEqual((await self.task(req)).stage, "blocked")
        self.assertNotIn(registry_key(str(source)), await self.config_paths())

    async def test_unsupported_rename_cannot_reopen_replaced_agent_directory(self):
        from memora.application.agent_memory import AgentMemory
        from memora.infrastructure.project_storage import StorageCapabilityUnavailable

        workspace = await self.workspace()
        project = await self.service.create(
            workspace, "Assistant", agent_request=str(uuid4())
        )
        agents = AgentService(self.sessions, self.service)
        credential = await agents.manage(workspace, project.owner_agent_id, "issue")
        actor = await agents.authenticate(credential["token"])
        memory = AgentMemory(agents, actor)
        self.write_note(project)
        source = Path(project.root_path)
        req = str(uuid4())

        def replace_before_failure(*args, **kwargs):
            source.rename(source.with_name("original"))
            source.mkdir()
            (source / "foreign.md").write_text("foreign", encoding="utf8")
            raise StorageCapabilityUnavailable

        with (
            patch(
                "memora.infrastructure.project_storage._exclusive_rename",
                side_effect=replace_before_failure,
            ),
            self.assertRaises(ProjectRenameBlocked),
        ):
            await self.rename(project.id, "New", move_directory=True, request_id=req)
        self.assertEqual((await self.task(req)).stage, "blocked")
        with self.assertRaises(ProjectRenameBlocked):
            await memory.read(project.id, "foreign.md")
        self.assertNotIn(registry_key(str(source)), await self.config_paths())
        self.assertEqual(read_text_file(source / "foreign.md"), "foreign")

    async def seed_task_and_move(
        self,
        project,
        *,
        target="移动中",
        extra_target_file=None,
        remove_source=False,
        keep_source=False,
    ):
        request_id = str(uuid4())
        workspace = await self.workspace()
        source = Path(project.root_path)
        manifest = directory_manifest(source)
        task = ProjectRenameTask(
            workspace_id=self.workspace_id,
            project_id=project.id,
            request_id=request_id,
            source_name=project.name,
            target_name=target,
            source_directory=project.directory_name,
            target_directory=target,
            move_directory=True,
            expected_revision=0,
            stage="prepared",
            manifest=manifest,
        )
        async with self.sessions() as session:
            session.add(task)
            await session.execute(
                update(Workspace)
                .where(Workspace.id == self.workspace_id)
                .values(sync_pending=True)
            )
            await session.commit()
        if not keep_source:
            await asyncio.to_thread(
                rename_project_directory,
                self.service.user_storage(workspace),
                str(project.directory_name),
                target,
            )
        target_path = self.service.user_storage(workspace).project_root(target)
        if keep_source:
            await asyncio.to_thread(shutil.copytree, source, target_path)
        if extra_target_file is not None:
            target_path.mkdir(parents=True, exist_ok=True)
            (target_path / extra_target_file).write_text("新写入", encoding="utf-8")
        if remove_source:
            if path_exists(source):
                await asyncio.to_thread(shutil.rmtree, source)
            if path_exists(target_path):
                await asyncio.to_thread(shutil.rmtree, target_path)
        return request_id, target_path, manifest

    async def test_manifest_scan_error_blocks_recovery(self):
        project = await self.create("扫描项目")
        self.write_note(project)
        request_id, target_path, _ = await self.seed_task_and_move(
            project, target="扫描目标"
        )
        (target_path / "外部子目录").mkdir(parents=True, exist_ok=True)
        (target_path / "外部子目录" / "新增.md").write_text("新增", encoding="utf-8")
        from memora.infrastructure import project_storage as storage_module

        real_walk = storage_module.os.walk

        def strict_walk(root, *, followlinks=False, onerror=None):
            if Path(root).name == "扫描目标":
                onerror(OSError("模拟目录不可读"))
                return iter(())
            return real_walk(root, followlinks=followlinks, onerror=onerror)

        with patch("memora.infrastructure.project_storage.os.walk", new=strict_walk):
            await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")

    async def test_engine_start_reuses_verified_publication_scope(self):
        from memora.api import dependencies as dependency_module

        project = await self.create("启动发布")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.sync_registry",
                new=AsyncMock(side_effect=OSError("engine offline")),
            ),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.rename(
                project.id,
                "启动目标",
                move_directory=True,
                expected_version=0,
                request_id=request_id,
            )
        self.assertEqual((await self.task(request_id)).stage, "committed")
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        with (
            patch.object(dependency_module, "projects", new=self.service),
            self.service.publication_scope({project.id}),
        ):
            self.assertTrue(await dependency_module.publish_before_start(storage))
        target = storage.project_root("启动目标")
        self.assertIn(registry_key(str(target)), await self.config_paths(workspace))

    async def test_normal_project_rename_succeeds_while_another_is_blocked(self):
        blocked_project = await self.create("阻塞项目")
        self.write_note(blocked_project)
        blocked_request, _, _ = await self.seed_task_and_move(
            blocked_project, target="阻塞目标", extra_target_file="外部.md"
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(blocked_request)).stage, "blocked")
        project = await self.create("正常项目")
        self.write_note(project)
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch("memora.application.projects.sync_registry", new=AsyncMock()),
            patch(
                "memora.application.projects.read_project_registry",
                new=AsyncMock(
                    return_value=[
                        (
                            1,
                            "external-b",
                            str(
                                self.service.user_storage(
                                    await self.workspace()
                                ).project_root("正常目标")
                            ),
                        )
                    ]
                ),
            ),
            patch.object(
                self.service,
                "resolve_memory_id",
                new=AsyncMock(return_value="external-b"),
            ),
            patch.object(
                self.service,
                "_runtime_ensure",
                AsyncMock(return_value={"running": True, "url": "http://engine"}),
            ),
        ):
            moved = await self.rename(
                project.id,
                "正常目标",
                move_directory=True,
                expected_version=0,
            )
        self.assertEqual(moved.name, "正常目标")
        self.assertEqual((await self.task(blocked_request)).stage, "blocked")
        self.assertIn(
            registry_key(moved.root_path),
            await self.config_paths(await self.workspace()),
        )

    async def test_unsupported_atomic_rename_rolls_back_safely(self):
        from memora.application.projects import ProjectRenameUnsupported
        from memora.infrastructure.project_storage import StorageCapabilityUnavailable

        project = await self.create("能力不足")
        self.write_note(project)
        with (
            patch(
                "memora.application.projects.rename_project_directory",
                side_effect=StorageCapabilityUnavailable("不支持"),
            ),
            self.assertRaises(ProjectRenameUnsupported),
        ):
            await self.rename(
                project.id,
                "能力目标",
                move_directory=True,
                expected_version=0,
            )
        current = await self.project(project.id)
        self.assertEqual(current.name, "能力不足")
        self.assertEqual(current.revision, 0)
        self.assertTrue(path_is_dir(project.root_path))

    async def test_external_source_recreation_during_move_is_blocked(self):
        project = await self.create("并发外部")
        self.write_note(project)
        source = Path(project.root_path)
        original = rename_project_directory

        def racing_rename(*args, **kwargs):
            result = original(*args, **kwargs)
            source.mkdir(parents=True, exist_ok=True)
            (source / "外部.md").write_text("外部写入", encoding="utf-8")
            return result

        with (
            patch(
                "memora.application.projects.rename_project_directory",
                side_effect=racing_rename,
            ),
            self.assertRaises(ProjectRenameBlocked),
        ):
            await self.rename(
                project.id,
                "并发目标",
                move_directory=True,
                expected_version=0,
            )
        self.assertTrue(path_exists(source))
        self.assertEqual(read_text_file(source / "外部.md"), "外部写入")
        self.assertEqual((await self.project(project.id)).revision, 0)

    async def test_prepared_uncommitted_task_restores_original_directory(self):
        project = await self.create("原项目")
        self.write_note(project)
        request_id, target_path, _ = await self.seed_task_and_move(
            project, target="目标项目"
        )
        self.assertFalse(path_exists(project.root_path))
        self.assertTrue(path_exists(target_path))
        restored_service = ProjectService(self.sessions, self.root, self.runtime)
        await restored_service.recover()
        self.assertTrue(path_is_dir(project.root_path))
        self.assertFalse(path_exists(target_path))
        base = Path(project.root_path) / "笔记.md"
        self.assertEqual(read_text_file(base), "合成笔记")
        current = await self.project(project.id)
        self.assertEqual(current.name, "原项目")
        self.assertEqual(current.revision, 0)
        task = await self.task(request_id)
        self.assertEqual(task.stage, "rolled_back")

    async def test_interruption_with_new_write_stops_without_overwrite(self):
        project = await self.create("原项目")
        self.write_note(project)
        request_id, target_path, _ = await self.seed_task_and_move(
            project, target="目标项目", extra_target_file="外部新写入.md"
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        task = await self.task(request_id)
        self.assertEqual(task.stage, "blocked")
        self.assertFalse(path_exists(project.root_path))
        self.assertEqual(read_text_file(target_path / "外部新写入.md"), "新写入")
        self.assertEqual((await self.project(project.id)).name, "原项目")

    async def test_both_ends_or_unknown_ownership_blocks(self):
        first = await self.create("双端")
        request_id, target_path, _ = await self.seed_task_and_move(
            first, target="双端目标", keep_source=True
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        self.assertTrue(path_is_dir(first.root_path))
        self.assertTrue(path_is_dir(target_path))
        second = await self.create("缺失两端")
        request_id2, target_path2, _ = await self.seed_task_and_move(
            second, target="缺失目标", remove_source=True
        )
        # Both directory ends are absent: ownership is unknown.
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(request_id2)).stage, "blocked")
        self.assertFalse(path_exists(second.root_path))
        self.assertFalse(path_exists(target_path2))

    async def test_committed_task_retries_registration_on_restart(self):
        workspace = await self.workspace()
        project = await self.create("原项目")
        self.write_note(project)
        source = Path(project.root_path)
        manifest = directory_manifest(source)
        request_id = str(uuid4())
        target_name = "已提交"
        target = self.service.user_storage(workspace).project_root(target_name)
        await asyncio.to_thread(
            rename_project_directory,
            self.service.user_storage(workspace),
            str(project.directory_name),
            target_name,
        )
        task = ProjectRenameTask(
            workspace_id=self.workspace_id,
            project_id=project.id,
            request_id=request_id,
            source_name=project.name,
            target_name=target_name,
            source_directory=project.directory_name,
            target_directory=target_name,
            move_directory=True,
            expected_revision=0,
            applied_revision=1,
            stage="committed",
            manifest=manifest,
        )
        async with self.sessions() as session:
            session.add(task)
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(
                    name=target_name,
                    directory_name=target_name,
                    directory_key=target_name.casefold(),
                    root_path=str(target),
                    revision=1,
                    memory_project_id=None,
                )
            )
            await session.execute(
                update(Workspace)
                .where(Workspace.id == self.workspace_id)
                .values(sync_pending=True)
            )
            await session.commit()
        runtime = AsyncMock(return_value={"running": True, "url": "http://engine"})
        restored = ProjectService(self.sessions, self.root, runtime)
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch("memora.application.projects.sync_registry", new=AsyncMock()) as sync,
            patch(
                "memora.application.projects.read_project_registry",
                new=AsyncMock(return_value=[(1, "external-new", str(target))]),
            ),
            patch.object(
                restored,
                "resolve_memory_id",
                new=AsyncMock(return_value="external-new"),
            ),
        ):
            await restored.recover()
        sync.assert_awaited_once_with("http://engine")
        task = await self.task(request_id)
        self.assertEqual(task.stage, "completed")
        updated = await self.project(project.id)
        self.assertEqual(updated.name, target_name)
        self.assertEqual(updated.memory_project_id, "external-new")
        self.assertEqual(updated.revision, 1)
        self.assertFalse((await self.workspace()).sync_pending)

    async def test_committed_task_with_new_write_blocks_registration(self):
        workspace = await self.workspace()
        project = await self.create("原项目")
        self.write_note(project)
        source = Path(project.root_path)
        manifest = directory_manifest(source)
        request_id = str(uuid4())
        target_name = "已提交"
        target = self.service.user_storage(workspace).project_root(target_name)
        await asyncio.to_thread(
            rename_project_directory,
            self.service.user_storage(workspace),
            str(project.directory_name),
            target_name,
        )
        (target / "新写入.md").write_text("新增", encoding="utf-8")
        task = ProjectRenameTask(
            workspace_id=self.workspace_id,
            project_id=project.id,
            request_id=request_id,
            source_name=project.name,
            target_name=target_name,
            source_directory=project.directory_name,
            target_directory=target_name,
            move_directory=True,
            expected_revision=0,
            applied_revision=1,
            stage="committed",
            manifest=manifest,
        )
        async with self.sessions() as session:
            session.add(task)
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(
                    name=target_name,
                    directory_name=target_name,
                    directory_key=target_name.casefold(),
                    root_path=str(target),
                    revision=1,
                    memory_project_id=None,
                )
            )
            await session.execute(
                update(Workspace)
                .where(Workspace.id == self.workspace_id)
                .values(sync_pending=True)
            )
            await session.commit()
        runtime = AsyncMock(return_value={"running": True, "url": "http://engine"})
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch("memora.application.projects.sync_registry", new=AsyncMock()) as sync,
        ):
            await ProjectService(self.sessions, self.root, runtime).recover()
        sync.assert_not_awaited()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        self.assertIsNone((await self.project(project.id)).memory_project_id)
        self.assertTrue((await self.workspace()).sync_pending)

    async def test_recreated_source_directory_blocks_completion(self):
        project = await self.create("原名")
        self.write_note(project)
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        request_id, target_path, _ = await self.seed_task_and_move(
            project, target="新名"
        )
        # An external program recreates the original directory after the move.
        recreated = storage.project_root("原名")
        recreated.mkdir(parents=True)
        (recreated / "外部.md").write_text("外部写入", encoding="utf-8")
        runtime = AsyncMock(return_value={"running": True, "url": "http://engine"})
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch("memora.application.projects.sync_registry", new=AsyncMock()) as sync,
        ):
            await ProjectService(self.sessions, self.root, runtime).recover()
        sync.assert_not_awaited()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        self.assertEqual((await self.project(project.id)).revision, 0)
        self.assertTrue(path_exists(target_path))

    async def test_registration_failure_after_commit_stays_retryable(self):
        project = await self.create("提交后失败")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.sync_registry",
                new=AsyncMock(side_effect=OSError("engine offline")),
            ),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.rename(
                project.id,
                "提交后目标",
                move_directory=True,
                expected_version=0,
                request_id=request_id,
            )
        task = await self.task(request_id)
        self.assertEqual(task.stage, "committed", task.stage)
        current = await self.project(project.id)
        self.assertEqual(current.name, "提交后目标")
        self.assertEqual(current.revision, 1)
        # A retry with the original request finishes the registration.
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch("memora.application.projects.sync_registry", new=AsyncMock()),
            patch(
                "memora.application.projects.read_project_registry",
                new=AsyncMock(
                    return_value=[
                        (
                            1,
                            "external-new",
                            str(
                                self.service.user_storage(
                                    await self.workspace()
                                ).project_root("提交后目标")
                            ),
                        )
                    ]
                ),
            ),
            patch.object(
                self.service,
                "resolve_memory_id",
                new=AsyncMock(return_value="external-new"),
            ),
            patch.object(
                self.service,
                "_runtime_ensure",
                AsyncMock(return_value={"running": True, "url": "http://engine"}),
            ),
        ):
            retry = await self.rename(
                project.id,
                "提交后目标",
                move_directory=True,
                expected_version=1,
                request_id=request_id,
            )
        self.assertEqual(retry.name, "提交后目标")
        self.assertEqual((await self.task(request_id)).stage, "completed")

    async def test_committed_retry_with_new_target_write_blocks(self):
        project = await self.create("提交后写入")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.sync_registry",
                new=AsyncMock(side_effect=OSError("engine offline")),
            ),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.rename(
                project.id,
                "提交后写入目标",
                move_directory=True,
                expected_version=0,
                request_id=request_id,
            )
        self.assertEqual((await self.task(request_id)).stage, "committed")
        current = await self.project(project.id)
        (Path(current.root_path) / "外部新写入.md").write_text(
            "外部写入", encoding="utf-8"
        )
        with self.assertRaises(ProjectRenameBlocked):
            await self.rename(
                project.id,
                "提交后写入目标",
                move_directory=True,
                expected_version=1,
                request_id=request_id,
            )
        self.assertEqual((await self.task(request_id)).stage, "blocked")

    async def test_completed_rename_replay_returns_original_after_new_content(self):
        project = await self.create("重验项目")
        self.write_note(project)
        request_id = str(uuid4())
        moved = await self.rename(
            project.id,
            "重验目标",
            move_directory=True,
            expected_version=0,
            request_id=request_id,
        )
        self.assertEqual(moved.name, "重验目标")
        external = Path(moved.root_path) / "外部新.md"
        external.write_text("外部", encoding="utf-8")
        duplicate = await self.rename(
            project.id,
            "重验目标",
            move_directory=True,
            expected_version=0,
            request_id=request_id,
        )
        self.assertEqual(duplicate.name, "重验目标")
        self.assertEqual(duplicate.revision, 1)
        self.assertEqual((await self.task(request_id)).stage, "completed")

    async def test_blocked_project_is_never_published_to_engine_config(self):
        project = await self.create("隔离项目")
        self.write_note(project)
        request_id, _, _ = await self.seed_task_and_move(
            project, target="隔离目标", extra_target_file="外部新写入.md"
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        task = await self.task(request_id)
        self.assertEqual(task.stage, "blocked")
        workspace = await self.workspace()
        self.assertTrue(await self.service._publish(workspace))
        # The blocked project's directory must stay out of the engine config.
        blocked_root = self.service.user_storage(workspace).project_root("隔离目标")
        self.assertNotIn(
            registry_key(str(blocked_root)),
            await self.config_paths(await self.workspace()),
        )
        self.assertNotIn(
            registry_key(project.root_path),
            await self.config_paths(await self.workspace()),
        )

    async def test_new_request_cannot_move_a_blocked_project(self):
        project = await self.create("阻断原项目")
        self.write_note(project)
        request_id, target_path, _ = await self.seed_task_and_move(
            project, target="阻断目标", extra_target_file="外部新写入.md"
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        with self.assertRaises(ProjectRenameBlocked):
            await self.rename(
                project.id,
                "另一个目标",
                move_directory=True,
                expected_version=0,
                request_id=str(uuid4()),
            )
        self.assertEqual(read_text_file(target_path / "外部新写入.md"), "新写入")


class ConcurrencyAndContractTests(RelocationBase):
    async def test_concurrent_renames_only_one_wins(self):
        project = await self.create()
        self.write_note(project)
        first = self.rename(
            project.id, "甲目标", move_directory=True, expected_version=0
        )
        second = self.rename(
            project.id, "乙目标", move_directory=True, expected_version=0
        )
        results = await asyncio.gather(first, second, return_exceptions=True)
        successes = [item for item in results if not isinstance(item, Exception)]
        failures = [item for item in results if isinstance(item, Exception)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ProjectVersionConflict)
        winner = successes[0]
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        self.assertTrue(path_is_dir(storage.project_root(winner.directory_name)))
        loser_name = "乙目标" if winner.directory_name == "甲目标" else "甲目标"
        self.assertFalse(path_exists(storage.project_root(loser_name)))
        self.assertEqual((await self.project(project.id)).revision, 1)

    async def test_concurrent_create_and_rename_never_overwrite(self):
        project = await self.create()
        created, renamed = await asyncio.gather(
            self.create("移动目标"),
            self.rename(
                project.id, "移动目标", move_directory=True, expected_version=0
            ),
            return_exceptions=True,
        )
        outcomes = [created, renamed]
        successes = [item for item in outcomes if not isinstance(item, Exception)]
        failures = [item for item in outcomes if isinstance(item, Exception)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(
            failures[0], (ProjectNameConflict, ProjectTargetOccupied, ProjectNotFound)
        )
        workspace = await self.workspace()
        target = self.service.user_storage(workspace).project_root("移动目标")
        self.assertTrue(path_is_dir(target))
        rows = await self.service.list_active(workspace)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.name for row in rows}, {"原始项目", "移动目标"})
        self.assertEqual(
            len({row.directory_key for row in rows if row.directory_key}), 2
        )

    async def test_concurrent_archive_and_rename_preserve_files(self):
        await self.create("默认项目")
        project = await self.create("非默认")
        self.write_note(project)
        archived, renamed = await asyncio.gather(
            self.service.delete(await self.workspace(), project.id),
            self.rename(
                project.id, "归档移动", move_directory=True, expected_version=0
            ),
            return_exceptions=True,
        )
        async with self.sessions() as session:
            row = await session.get(Project, project.id)
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        if isinstance(archived, Exception):
            self.assertIsInstance(archived, ProjectNotFound)
            self.assertEqual(row.state, "active")
            self.assertEqual(row.name, "归档移动")
            self.assertTrue(path_is_dir(storage.project_root("归档移动")))
        elif isinstance(renamed, Exception):
            self.assertIsInstance(renamed, ProjectNotFound)
            self.assertEqual(row.state, "deleted")
            self.assertEqual(row.name, "非默认")
            self.assertTrue(path_is_dir(storage.project_root("非默认")))
        else:
            self.assertEqual(row.state, "deleted")
            self.assertEqual(row.name, "归档移动")
            self.assertTrue(path_is_dir(storage.project_root("归档移动")))
        self.assertEqual(
            first_note_text(row.root_path),
            "合成笔记",
        )

    async def test_case_only_move_recovers_after_interruption(self):
        project = await self.create("Reports")
        self.write_note(project)
        workspace = await self.workspace()
        source = Path(project.root_path)
        manifest = directory_manifest(source)
        request_id = str(uuid4())
        async with self.sessions() as session:
            session.add(
                ProjectRenameTask(
                    workspace_id=self.workspace_id,
                    project_id=project.id,
                    request_id=request_id,
                    source_name=project.name,
                    target_name="reports",
                    source_directory="Reports",
                    target_directory="reports",
                    temporary_directory="memora-rename-interrupt",
                    move_directory=True,
                    expected_revision=0,
                    stage="prepared",
                    manifest=manifest,
                )
            )
            await session.commit()
        await asyncio.to_thread(
            rename_project_directory,
            self.service.user_storage(workspace),
            "Reports",
            "reports",
            temporary_name="memora-rename-interrupt",
        )
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        task = await self.task(request_id)
        self.assertEqual(task.stage, "rolled_back", task.stage)
        self.assertTrue(path_is_dir(source))
        self.assertEqual(read_text_file(source / "笔记.md"), "合成笔记")
        self.assertEqual((await self.project(project.id)).revision, 0)

    async def test_rename_settings_and_vector_status_do_not_deadlock(self):
        from memora.application.indexing import IndexService

        project = await self.create()
        workspace = await self.workspace()
        indexer = IndexService(self.root, self.service)
        self.addAsyncCleanup(indexer.close)
        delay_entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_read(*args, **kwargs):
            delay_entered.set()
            await release.wait()
            return {}

        async def settings():
            with patch.object(
                indexer, "_save_settings_locked", wraps=indexer._save_settings_locked
            ):
                return await indexer.save_settings(
                    workspace, {"semantic_embedding_provider": "fastembed"}, (), False
                )

        async def vector():
            async with self.service.project_gate(project.id):
                return await indexer.current(workspace)

        async def move():
            return await self.rename(
                project.id, "并发目标", move_directory=True, expected_version=0
            )

        with patch(
            "memora.application.indexing.workspace_configs.read",
            new=AsyncMock(side_effect=slow_read),
        ):
            settings_task = asyncio.create_task(settings())
            await asyncio.wait_for(delay_entered.wait(), 5)
            vector_task = asyncio.create_task(vector())
            move_task = asyncio.create_task(move())
            await asyncio.sleep(0.05)
            release.set()
            results = await asyncio.wait_for(
                asyncio.gather(settings_task, vector_task, move_task),
                15,
            )
        self.assertIsNone(results[0])
        self.assertEqual(results[2].name, "并发目标")

    async def test_rename_holds_maintenance_even_when_engine_offline(self):
        from contextlib import asynccontextmanager

        from memora import manager

        project = await self.create()
        entered: list[bool] = []
        original = manager.index_maintenance

        @asynccontextmanager
        async def spy(home):
            entered.append(True)
            async with original(home):
                yield

        with patch("memora.application.projects.index_maintenance", new=spy):
            moved = await self.rename(
                project.id, "离线移动", move_directory=True, expected_version=0
            )
        self.assertEqual(moved.name, "离线移动")
        self.assertTrue(entered)

    async def test_same_name_directory_move_is_display_only(self):
        project = await self.create("Reports")
        self.write_note(project)
        moved = await self.rename(
            project.id,
            "Reports",
            move_directory=True,
            expected_version=0,
        )
        self.assertEqual(moved.name, "Reports")
        self.assertEqual(moved.revision, 1)
        self.assertTrue(path_is_dir(project.root_path))
        self.assertEqual(
            read_text_file(Path(project.root_path) / "笔记.md"), "合成笔记"
        )

    async def test_unicode_equivalent_directories_block_recovery(self):
        project = await self.create("Straße")
        self.write_note(project)
        request_id = str(uuid4())
        moved = await self.rename(
            project.id,
            "Strasse",
            move_directory=True,
            expected_version=0,
            request_id=request_id,
        )
        self.assertEqual(moved.name, "Strasse")
        source = self.service.user_storage(await self.workspace()).project_root(
            "Straße"
        )
        source.mkdir(parents=True, exist_ok=True)
        (source / "外部.md").write_text("外部", encoding="utf-8")
        # Turn the committed task back into a restart-recovery scenario.
        async with self.sessions() as session:
            await session.execute(
                update(ProjectRenameTask)
                .where(ProjectRenameTask.request_id == request_id)
                .values(stage="committed")
            )
            await session.commit()
        await ProjectService(self.sessions, self.root, self.runtime).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")

    async def test_unresolved_committed_project_is_excluded_from_normal_publish(self):
        project = await self.create("未决发布")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("memora.application.projects.runtime_active", return_value=True),
            patch(
                "memora.application.projects.sync_registry",
                new=AsyncMock(side_effect=OSError("engine offline")),
            ),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.rename(
                project.id,
                "未决目标",
                move_directory=True,
                expected_version=0,
                request_id=request_id,
            )
        self.assertEqual((await self.task(request_id)).stage, "committed")
        target = self.service.user_storage(await self.workspace()).project_root(
            "未决目标"
        )
        (target / "外部新.md").write_text("外部", encoding="utf-8")
        await self.create("另一个项目")
        self.assertNotIn(
            registry_key(str(target)),
            await self.config_paths(await self.workspace()),
        )
        workspace = await self.workspace()
        self.assertTrue(workspace.sync_pending)
        self.assertFalse(await self.service.synchronize(workspace))
        self.assertTrue((await self.workspace()).sync_pending)

    async def test_rename_waits_for_project_gate_and_later_writes_see_new_root(self):
        project = await self.create()
        self.write_note(project)
        request_id = str(uuid4())
        async with self.service.project_gate(project.id):
            pending = asyncio.create_task(
                self.rename(
                    project.id,
                    "排空后",
                    move_directory=True,
                    expected_version=0,
                    request_id=request_id,
                )
            )
            await asyncio.sleep(0.05)
            self.assertFalse(pending.done())
            self.assertTrue(path_is_dir(project.root_path))
            (Path(project.root_path) / "等待中.md").write_text(
                "已排空", encoding="utf-8"
            )
        moved = await pending
        self.assertEqual(moved.name, "排空后")
        new_file = Path(moved.root_path) / "等待中.md"
        self.assertEqual(read_text_file(new_file), "已排空")

    async def test_concurrent_revoke_and_rename_preserve_grants_and_files(self):
        workspace = await self.workspace()
        shared = await self.service.create(workspace, "共享项目", shared=True)
        self.write_note(shared)
        agent_request = str(uuid4())
        await self.service.create(workspace, "观察者", agent_request=agent_request)
        async with self.sessions() as session:
            agent = await session.scalar(
                select(Agent).where(
                    Agent.workspace_id == self.workspace_id,
                    Agent.name == "观察者",
                )
            )
        agents = AgentService(self.sessions, self.service)
        await agents.set_member(workspace, shared.id, agent.id, "write", 0)
        async with self.sessions() as session:
            shared_row = await session.get(Project, shared.id)
        revoke = agents.set_member(
            workspace, shared.id, agent.id, "none", shared_row.permission_version
        )
        rename = self.rename(
            shared.id, "共享移动", move_directory=True, expected_version=0
        )
        await asyncio.gather(revoke, rename)
        updated = await self.project(shared.id)
        storage = self.service.user_storage(workspace)
        self.assertEqual(updated.name, "共享移动")
        self.assertEqual(updated.visibility, "workspace_shared")
        self.assertTrue(storage.project_root("共享移动").is_dir())
        async with self.sessions() as session:
            grant = await session.scalar(
                select(ProjectAgentGrant).where(
                    ProjectAgentGrant.project_id == shared.id,
                    ProjectAgentGrant.agent_id == agent.id,
                )
            )
            self.assertIsNotNone(grant.revoked_at)
        self.assertGreater(updated.permission_version, 0)

    async def test_overview_waits_for_project_gate(self):
        project = await self.create()
        self.write_note(project)
        agents = SimpleNamespace(credential_count=AsyncMock(return_value=2))
        workspace = await self.workspace()
        async with self.service.project_gate(project.id):
            pending = asyncio.create_task(
                knowledge_overview(workspace, self.service, agents)
            )
            await asyncio.sleep(0.05)
            self.assertFalse(pending.done())
        result = await pending
        self.assertEqual(result.projects, 1)
        self.assertEqual(result.notes, 1)
        self.assertEqual(result.credentials, 2)

    async def test_shared_mode_obeys_instance_coordinate_order(self):
        project = await self.create()
        self.write_note(project)
        with (
            patch("memora.application.projects.shared_engine", return_value=True),
            patch(
                "memora.application.projects.workspace_storage",
                side_effect=lambda root, ws: self.service.user_storage(ws),
            ),
        ):
            # The service's own coordinate() holds the shared instance lock;
            # a child task must not enter it concurrently.
            entered = asyncio.Event()
            release = asyncio.Event()

            async def nested():
                async with self.service.coordinate():
                    entered.set()
                    await release.wait()

            async def outside():
                async with self.service.coordinate():
                    return True

            child = asyncio.create_task(nested())
            await entered.wait()
            other = asyncio.create_task(outside())
            await asyncio.sleep(0.02)
            self.assertFalse(other.done())
            release.set()
            await asyncio.gather(child, other)
            moved = await self.rename(
                project.id, "共享移动", move_directory=True, expected_version=0
            )
            self.assertEqual(moved.name, "共享移动")
            self.assertTrue(
                self.service.user_storage(await self.workspace())
                .project_root("共享移动")
                .is_dir()
            )


class RenameApiContractTests(RelocationBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.workspace_obj = await self.workspace()
        self.api_app = FastAPI()
        self.api_app.include_router(project_api.router)
        self.api_app.dependency_overrides[project_api.authenticated_user] = lambda: (
            SimpleNamespace(id=self.owner, email="test@example.com")
        )
        self.api_app.state.projects = self.service

    async def api_client(self):
        return AsyncClient(
            transport=ASGITransport(app=self.api_app), base_url="http://test"
        )

    async def test_rename_with_missing_directory_returns_409_hint(self):
        project = await self.create("丢失目录")
        remove_empty_directory(project.root_path)
        with (
            patch.object(project_api, "project_service", new=self.service),
            patch.object(
                project_api,
                "user_workspace",
                new=AsyncMock(return_value=self.workspace_obj),
            ),
        ):
            async with await self.api_client() as client:
                response = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json={
                        "name": "新名",
                        "move_directory": True,
                        "expected_version": 0,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn("恢复原目录", response.json()["detail"])
                self.assertNotIn(
                    "新建同名空文件夹", response.json()["detail"].split("；")[0] + "；"
                )

    async def test_agent_memory_maps_blocked_relocation_to_409(self):
        with self.assertRaises(HTTPException) as caught:
            async with memory_errors():
                raise ProjectRenameBlocked
        self.assertEqual(caught.exception.status_code, 409)

    async def test_search_waits_for_project_gate(self):
        project = await self.create()
        payload = {
            "project_ids": [project.id],
            "q": "合成",
            "mode": "indexed",
        }
        with (
            patch.object(project_api, "project_service", new=self.service),
            patch.object(
                project_api,
                "user_workspace",
                new=AsyncMock(return_value=self.workspace_obj),
            ),
            patch.object(
                project_api,
                "indexed_search",
                new=AsyncMock(return_value=[{"project_id": project.id}]),
            ) as indexed,
        ):
            async with await self.api_client() as client:
                async with self.service.project_gate(project.id):
                    pending = asyncio.create_task(
                        client.post("/api/workspace/projects/search", json=payload)
                    )
                    await asyncio.sleep(0.05)
                    self.assertFalse(pending.done())
                response = await pending
                self.assertEqual(response.status_code, 200, response.text)
                indexed.assert_awaited_once()

    async def test_blocked_relocation_refuses_project_access(self):
        project = await self.create("入口项目")
        self.write_note(project)
        request_id = str(uuid4())
        await self.rename(
            project.id,
            "入口目标",
            move_directory=True,
            expected_version=0,
            request_id=request_id,
        )
        async with self.sessions() as session:
            await session.execute(
                update(ProjectRenameTask)
                .where(
                    ProjectRenameTask.workspace_id == self.workspace_id,
                    ProjectRenameTask.request_id == request_id,
                )
                .values(stage="blocked")
            )
            await session.commit()
        user = SimpleNamespace(id=self.owner, email="test@example.com")
        with (
            patch(
                "memora.api.dependencies.user_workspace",
                new=AsyncMock(return_value=self.workspace_obj),
            ),
            patch("memora.api.dependencies.projects", new=self.service),
            self.assertRaises(HTTPException) as caught,
        ):
            async with project_access(user, project.id, Action.READ):
                pass
        self.assertEqual(caught.exception.status_code, 409)

    async def test_patch_rename_contract_duplicate_and_conflicts(self):
        project = await self.create()
        request_id = str(uuid4())
        payload = {
            "name": "契约名称",
            "move_directory": False,
            "expected_version": 0,
            "request_id": request_id,
        }
        with (
            patch.object(project_api, "project_service", new=self.service),
            patch.object(
                project_api,
                "user_workspace",
                new=AsyncMock(return_value=self.workspace_obj),
            ),
        ):
            async with await self.api_client() as client:
                response = await client.patch(
                    f"/api/workspace/projects/{project.id}/name", json=payload
                )
                self.assertEqual(response.status_code, 200, response.text)
                first = response.json()
                self.assertEqual(first["id"], project.id)
                self.assertEqual(first["name"], "契约名称")
                self.assertEqual(first["revision"], 1)
                self.assertNotIn("root_path", first)
                self.assertNotIn("path", first)
                duplicate = await client.patch(
                    f"/api/workspace/projects/{project.id}/name", json=payload
                )
                self.assertEqual(duplicate.status_code, 200, duplicate.text)
                self.assertEqual(duplicate.json(), first)
                stale = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json=payload
                    | {
                        "name": "过期",
                        "expected_version": 0,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(stale.status_code, 409)
                await self.create("占用名称")
                occupied = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json={
                        "name": "占用名称",
                        "move_directory": True,
                        "expected_version": 1,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(occupied.status_code, 409)
                invalid_name = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json={
                        "name": "../越界",
                        "move_directory": False,
                        "expected_version": 1,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(invalid_name.status_code, 422)
                missing_flag = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json={
                        "name": "缺字段",
                        "expected_version": 1,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(missing_flag.status_code, 422)
                extra = await client.patch(
                    f"/api/workspace/projects/{project.id}/name",
                    json={
                        "name": "多余字段",
                        "move_directory": False,
                        "expected_version": 1,
                        "request_id": str(uuid4()),
                        "path": "escape",
                    },
                )
                self.assertEqual(extra.status_code, 422)
                not_found = await client.patch(
                    f"/api/workspace/projects/{uuid4()}/name",
                    json={
                        "name": "不存在",
                        "move_directory": False,
                        "expected_version": 0,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(not_found.status_code, 404)


if __name__ == "__main__":
    unittest.main()
