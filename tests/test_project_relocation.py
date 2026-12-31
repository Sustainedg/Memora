"""B1 relocation contract: isolated storage, database, and synthetic notes only."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from datetime import UTC, datetime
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
    ProjectQuarantined,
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
    ProjectReassociationCandidate,
    ProjectRenameTask,
    Workspace,
)
from memora.infrastructure.notes.views import registry_key
from memora.infrastructure.project_storage import (
    directory_manifest,
    manifest_root_identity,
    project_directory_state,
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


def compat_engine(root, runtime=None):
    from tests import legacy_engine

    return legacy_engine.compat_engine(Path(root), runtime)


class RelocationBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(await asyncio.to_thread(os.path.realpath, self.temporary.name))
        from memora.infrastructure.engines.basic_memory import (
            runtime as runtime_module,
        )
        from memora.infrastructure.engines.basic_memory.runtime import (
            BasicMemoryRuntime,
            bind_runtime,
        )

        old_runtime = runtime_module._DEFAULT_RUNTIME
        bind_runtime(BasicMemoryRuntime(self.root))
        self.addCleanup(
            lambda: setattr(runtime_module, "_DEFAULT_RUNTIME", old_runtime)
        )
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
        self.service = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        )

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
            patch("tests.legacy_engine.read_project_registry", return_value=rows),
            patch("tests.legacy_engine.update_project_path") as upstream,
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.read_project_registry", return_value=rows),
            patch(
                "tests.legacy_engine.update_project_path",
                side_effect=applied_but_timed_out,
            ) as move,
            patch("tests.legacy_engine.sync_registry") as sync,
        ):
            with self.assertRaises(ProjectRegistryUnavailable):
                await self.rename(
                    project.id, "Moved", move_directory=True, request_id=req
                )
            task = await self.task(req)
            self.assertEqual(task.source_memory_project_id, external)
            self.assertEqual(task.stage, "committed")
            sync.assert_not_awaited()
            service = ProjectService(
                self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
            )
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.read_project_registry", return_value=rows),
            patch(
                "tests.legacy_engine.update_project_path",
                side_effect=TimeoutError,
            ) as move,
            patch("tests.legacy_engine.sync_registry") as sync,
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.read_project_registry", return_value=rows),
            patch(
                "tests.legacy_engine.update_project_path", side_effect=OSError
            ) as move,
            patch("tests.legacy_engine.sync_registry") as sync,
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
            await ProjectService(
                self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
            ).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")

    async def test_engine_start_reuses_verified_publication_scope(self):
        from memora.api import dependencies as dependency_module

        project = await self.create("启动发布")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch(
                "tests.legacy_engine.sync_registry",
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
        self.assertEqual((await self.task(blocked_request)).stage, "blocked")
        project = await self.create("正常项目")
        self.write_note(project)
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()),
            patch(
                "tests.legacy_engine.read_project_registry",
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
                self.service.engine.runtime,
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
        self.assertEqual((await self.project(moved.id)).memory_project_id, "external-b")
        self.assertFalse((await self.workspace()).sync_pending)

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
        restored_service = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        )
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        self.assertTrue(path_is_dir(first.root_path))
        self.assertTrue(path_is_dir(target_path))
        second = await self.create("缺失两端")
        request_id2, target_path2, _ = await self.seed_task_and_move(
            second, target="缺失目标", remove_source=True
        )
        # Both directory ends are absent: ownership is unknown.
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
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
        restored = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, runtime)
        )
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
            patch(
                "tests.legacy_engine.read_project_registry",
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
        ):
            await ProjectService(
                self.sessions, self.root, engine=compat_engine(self.root, runtime)
            ).recover()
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
        ):
            await ProjectService(
                self.sessions, self.root, engine=compat_engine(self.root, runtime)
            ).recover()
        sync.assert_not_awaited()
        self.assertEqual((await self.task(request_id)).stage, "blocked")
        self.assertEqual((await self.project(project.id)).revision, 0)
        self.assertTrue(path_exists(target_path))

    async def test_registration_failure_after_commit_stays_retryable(self):
        project = await self.create("提交后失败")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch(
                "tests.legacy_engine.sync_registry",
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
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()),
            patch(
                "tests.legacy_engine.read_project_registry",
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
                self.service.engine.runtime,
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
        registered = await self.project(project.id)
        self.assertEqual(registered.memory_project_id, "external-new")
        self.assertFalse((await self.workspace()).sync_pending)
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(Project).where(
                        Project.workspace_id == self.workspace_id,
                        Project.directory_name == "提交后目标",
                    )
                )
            ).all()
        self.assertEqual(len(rows), 1)

    async def test_committed_retry_with_new_target_write_blocks(self):
        project = await self.create("提交后写入")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch(
                "tests.legacy_engine.sync_registry",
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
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

        with patch.object(
            indexer.engine.config,
            "read_raw_config",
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

        with patch("tests.legacy_engine.index_maintenance", new=spy):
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
        await ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        ).recover()
        self.assertEqual((await self.task(request_id)).stage, "blocked")

    async def test_unresolved_committed_project_is_excluded_from_normal_publish(self):
        project = await self.create("未决发布")
        self.write_note(project)
        request_id = str(uuid4())
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch(
                "tests.legacy_engine.sync_registry",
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


class ReassociationBase(RelocationBase):
    async def trusted_write(self, project, filename="笔记.md", content="合成笔记"):
        path = self.write_note(project, filename, content)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        return path

    async def external_rename(self, project, new_name):
        source = Path(project.root_path)
        target = source.with_name(new_name)
        await asyncio.to_thread(os.rename, source, target)
        return target

    async def candidates(self, project, workspace=None):
        return await self.service.reassociation_candidates(
            workspace or await self.workspace(), project.id
        )

    async def reassociate(
        self,
        project_id,
        candidate_id,
        *,
        expected_version=0,
        request_id=None,
        workspace=None,
        service=None,
    ):
        return await (service or self.service).reassociate(
            workspace or await self.workspace(),
            project_id,
            candidate_id,
            expected_version=expected_version,
            request_id=request_id or str(uuid4()),
        )

    async def evidence(self, project_id):
        from memora.infrastructure.db.models import ProjectOwnershipEvidence

        async with self.sessions() as session:
            return await session.get(
                ProjectOwnershipEvidence, (self.workspace_id, project_id)
            )

    async def storage_view(self, workspace=None):
        from memora.api import workspace as workspace_api

        api_app = FastAPI()
        api_app.include_router(workspace_api.router)
        api_app.dependency_overrides[workspace_api.authenticated_user] = lambda: (
            SimpleNamespace(id=self.owner, email="test@example.com")
        )
        with (
            patch.object(workspace_api, "projects", self.service),
            patch.object(
                workspace_api,
                "user_workspace",
                new=AsyncMock(return_value=workspace or await self.workspace()),
            ),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=api_app), base_url="http://test"
            ) as client:
                response = await client.get("/api/workspace/storage")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), response.text


class ReassociationTests(ReassociationBase):
    async def test_external_rename_reassociates_with_saved_evidence_and_same_identity(
        self,
    ):
        project = await self.create("原项目")
        self.write_note(project)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        target = await self.external_rename(project, "外部改名")
        listed = await self.candidates(project)
        self.assertEqual(len(listed), 1)
        candidate = listed[0]
        self.assertEqual(candidate["name"], "外部改名")
        self.assertNotIn("root_path", candidate)
        self.assertNotIn("path", candidate)
        self.assertNotIn(str(self.root), str(candidate))
        request_id = str(uuid4())
        updated = await self.reassociate(
            project.id, candidate["candidate_id"], request_id=request_id
        )
        self.assertEqual(updated.id, project.id)
        self.assertEqual(updated.name, "原项目")
        self.assertEqual(updated.directory_name, "外部改名")
        self.assertEqual(updated.root_path, str(target))
        self.assertEqual(updated.revision, 1)
        self.assertEqual(read_text_file(target / "笔记.md"), "合成笔记")
        self.assertFalse(path_exists(project.root_path))
        self.assertIn(registry_key(str(target)), await self.config_paths())
        task = await self.task(request_id)
        self.assertEqual(task.operation, "reassociate")
        self.assertEqual(task.stage, "completed")
        self.assertFalse(task.move_directory)
        self.assertIsNone(task.temporary_directory)
        async with self.sessions() as session:
            stored = await session.get(
                ProjectReassociationCandidate, candidate["candidate_id"]
            )
            self.assertIsNotNone(stored.consumed_at)
        replay = await self.reassociate(
            project.id,
            candidate["candidate_id"],
            expected_version=0,
            request_id=request_id,
        )
        self.assertEqual(replay.revision, 1)
        self.assertEqual(await self.candidates(project), [])

    async def test_unknown_content_is_not_listed_or_claimed_without_matching_evidence(
        self,
    ):
        project = await self.create("有证据")
        self.write_note(project)
        # Unknown local content was never captured at a trusted checkpoint.
        target = await self.external_rename(project, "外部未知内容")
        self.write_note(type("P", (), {"root_path": str(target)})(), "未知.md", "未知")
        self.assertEqual(await self.candidates(project), [])
        self.assertFalse(path_exists(project.root_path))
        self.assertFalse(
            (await self.project(project.id)).directory_name == "外部未知内容"
        )

        # A different directory that happens to reuse the note text is unknown too.
        other = await self.create("另一项目")
        await self.trusted_write(other, "笔记.md", "合成笔记")
        other_target = await self.external_rename(other, "另一目录")
        listed = await self.candidates(other)
        self.assertEqual([item["name"] for item in listed], ["另一目录"])
        self.write_note(
            type("P", (), {"root_path": str(other_target)})(), "新写入.md", "未知"
        )
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(other.id, listed[0]["candidate_id"])
        current = await self.project(other.id)
        self.assertEqual(current.revision, 0)
        self.assertEqual(current.directory_name, other.directory_name)
        self.assertFalse(path_exists(other.root_path))
        self.assertTrue(other_target.is_dir())

    async def test_listing_excludes_occupied_archived_link_and_invalid_entries(self):
        project = await self.create("原项目")
        target = await self.external_rename(project, "唯一候选")
        occupied = await self.create("已占用")
        archived = await self.create("已归档")
        async with self.sessions() as session:
            await session.execute(
                update(Project).where(Project.id == archived.id).values(state="deleted")
            )
            await session.commit()
        workspace = await self.workspace()
        storage = self.service.user_storage(workspace)
        root = storage.project_root_dir
        (root / ".隐藏").mkdir()
        (root / "非法!名称").mkdir()
        (root / "普通文件.txt").write_text("x", encoding="utf-8")
        (root / "未知名").mkdir()
        (root / "未知名" / "文件.md").write_text("x", encoding="utf-8")
        link = root / "链接目录"
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError:
            link = None
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], ["唯一候选"])
        self.assertTrue(path_exists(occupied.root_path))
        self.assertTrue(path_exists(archived.root_path))
        self.assertTrue(path_exists(target))
        self.assertFalse(path_exists(project.root_path))
        self.assertTrue((root / "未知名").is_dir())
        if link is not None:
            self.assertNotIn("链接目录", [item["name"] for item in listed])

    async def test_other_user_and_other_project_candidates_are_rejected(self):
        project = await self.create("甲项目")
        target = await self.external_rename(project, "甲候选")
        candidate = (await self.candidates(project))[0]
        other_owner = str(uuid4())
        other_ws_id = str(uuid4())
        other_home = self.root / "users" / other_owner
        other_ws = Workspace(
            id=other_ws_id, owner_id=other_owner, data_dir=str(other_home)
        )
        async with self.sessions() as session:
            session.add(other_ws)
            await session.commit()
        other = await self.create("乙项目", workspace=other_ws)
        await asyncio.to_thread(Path(other.root_path).rmdir)
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(
                other.id, candidate["candidate_id"], workspace=other_ws
            )
        self.assertEqual((await self.project_row(other.id)).revision, 0)
        self.assertTrue(target.is_dir())
        self.assertFalse(path_exists(other.root_path))

        second = await self.create("同户另一项目")
        await asyncio.to_thread(Path(second.root_path).rmdir)
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(second.id, candidate["candidate_id"])
        self.assertEqual((await self.project(second.id)).revision, 0)
        self.assertEqual((await self.project(project.id)).revision, 0)

    async def test_expired_candidate_is_rejected_without_mutation(self):
        project = await self.create("过期项目")
        target = await self.external_rename(project, "过期候选")
        candidate = (await self.candidates(project))[0]
        async with self.sessions() as session:
            await session.execute(
                update(ProjectReassociationCandidate)
                .where(ProjectReassociationCandidate.id == candidate["candidate_id"])
                .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
            )
            await session.commit()
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(project.id, candidate["candidate_id"])
        current = await self.project(project.id)
        self.assertEqual(current.revision, 0)
        self.assertFalse(path_exists(project.root_path))
        self.assertTrue(target.is_dir())

    async def test_replaced_candidate_after_selection_is_rejected(self):
        project = await self.create("替换项目")
        self.write_note(project)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        target = await self.external_rename(project, "选择后替换")
        candidate = (await self.candidates(project))[0]
        await asyncio.to_thread(shutil.rmtree, target)
        await asyncio.to_thread(target.mkdir)
        # Keep the replacement observably different even on filesystems that
        # immediately reuse the removed directory's inode.
        (target / "笔记.md").write_text("替换后的笔记", encoding="utf-8")
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(project.id, candidate["candidate_id"])
        current = await self.project(project.id)
        self.assertEqual(current.revision, 0)
        self.assertEqual(current.directory_name, project.directory_name)
        self.assertFalse(path_exists(project.root_path))
        async with self.sessions() as session:
            stored = await session.get(
                ProjectReassociationCandidate, candidate["candidate_id"]
            )
            self.assertIsNone(stored.consumed_at)

    async def test_replaced_candidate_identity_only_is_rejected(self):
        project = await self.create("身份替换项目")
        self.write_note(project)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        target = await self.external_rename(project, "身份替换")
        candidate = (await self.candidates(project))[0]
        keep = target.with_name("保留原目录")
        await asyncio.to_thread(target.rename, keep)
        await asyncio.to_thread(shutil.copytree, keep, target)
        before = await asyncio.to_thread(directory_manifest, keep)
        after = await asyncio.to_thread(directory_manifest, target)
        self.assertNotEqual(
            manifest_root_identity(before), manifest_root_identity(after)
        )
        self.assertEqual(json.loads(before)["files"], json.loads(after)["files"])
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(project.id, candidate["candidate_id"])
        current = await self.project(project.id)
        self.assertEqual(current.revision, 0)
        self.assertEqual(current.directory_name, project.directory_name)
        self.assertFalse(path_exists(project.root_path))
        async with self.sessions() as session:
            stored = await session.get(
                ProjectReassociationCandidate, candidate["candidate_id"]
            )
            self.assertIsNone(stored.consumed_at)

    async def test_replaced_candidate_content_only_is_rejected(self):
        project = await self.create("内容替换项目")
        self.write_note(project)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        target = await self.external_rename(project, "内容替换")
        candidate = (await self.candidates(project))[0]
        before = await asyncio.to_thread(directory_manifest, target)
        (target / "笔记.md").write_text("替换后的正文", encoding="utf-8")
        after = await asyncio.to_thread(directory_manifest, target)
        self.assertEqual(manifest_root_identity(before), manifest_root_identity(after))
        self.assertNotEqual(json.loads(before)["files"], json.loads(after)["files"])
        with self.assertRaises(ProjectRenameBlocked):
            await self.reassociate(project.id, candidate["candidate_id"])
        current = await self.project(project.id)
        self.assertEqual(current.revision, 0)
        self.assertEqual(current.directory_name, project.directory_name)
        self.assertFalse(path_exists(project.root_path))
        async with self.sessions() as session:
            stored = await session.get(
                ProjectReassociationCandidate, candidate["candidate_id"]
            )
            self.assertIsNone(stored.consumed_at)

    async def test_bm_offline_keeps_committed_task_and_retry_restores_binding(self):
        project = await self.create("离线项目")
        self.write_note(project)
        await self.service.refresh_ownership_evidence(project.workspace_id, project.id)
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            await session.commit()
        target = await self.external_rename(project, "离线候选")
        candidate = (await self.candidates(project))[0]
        request_id = str(uuid4())
        rows = [(1, external, project.root_path)]
        with (
            patch("tests.legacy_engine.runtime_active", return_value=False),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: rows,
            ),
            patch(
                "tests.legacy_engine.update_project_path",
                new=AsyncMock(),
            ) as update_path,
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await self.reassociate(
                project.id,
                candidate["candidate_id"],
                request_id=request_id,
            )
        update_path.assert_not_awaited()
        sync.assert_not_awaited()
        task = await self.task(request_id)
        self.assertEqual(task.stage, "committed")
        self.assertEqual(task.source_memory_project_id, external)
        self.assertEqual(task.operation, "reassociate")
        current = await self.project(project.id)
        self.assertEqual(current.directory_name, "离线候选")
        self.assertEqual(current.revision, 1)
        self.assertIsNone(current.memory_project_id)
        self.assertFalse(path_exists(project.root_path))
        self.assertTrue(target.is_dir())

        async def apply_path(url, eid, path):
            self.assertEqual((url, eid, path), ("http://engine", external, target))
            rows[0] = (1, external, str(path))

        service = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        )
        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch.object(
                service.engine.runtime,
                "_runtime_ensure",
                new=AsyncMock(return_value={"running": True, "url": "http://engine"}),
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: rows,
            ),
            patch(
                "tests.legacy_engine.update_project_path",
                side_effect=apply_path,
            ) as moved,
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
            patch.object(
                service, "resolve_memory_id", new=AsyncMock(return_value=external)
            ),
        ):
            await service.recover()
        moved.assert_awaited_once()
        sync.assert_awaited_once()
        self.assertEqual((await self.task(request_id)).stage, "completed")
        restored = await self.project(project.id)
        self.assertEqual(restored.memory_project_id, external)
        self.assertEqual(restored.directory_name, "离线候选")
        self.assertFalse((await self.workspace()).sync_pending)

    async def test_missing_bound_directory_refuses_publication_without_mutation(self):
        project = await self.create("缺失绑定")
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id="external-missing")
            )
            await session.execute(
                update(Workspace)
                .where(Workspace.id == self.workspace_id)
                .values(sync_pending=False)
            )
            await session.commit()
        await asyncio.to_thread(Path(project.root_path).rmdir)
        with patch(
            "memora.infrastructure.engines.basic_memory.config_store.BasicMemoryConfigStore.sync_project_registry",
            new=AsyncMock(),
        ) as sync:
            self.assertFalse(
                await self.service._publish_all([await self.workspace()], shared=False)
            )
            sync.assert_not_awaited()
        self.assertFalse(path_exists(project.root_path))
        self.assertTrue((await self.workspace()).sync_pending)

    async def test_unknown_directory_not_exposed_under_existing_agent_grant(self):
        workspace = await self.workspace()
        project = await self.service.create(workspace, "共享项目", shared=True)
        await self.trusted_write(project)
        agent_request = str(uuid4())
        await self.service.create(workspace, "观察者", agent_request=agent_request)
        async with self.sessions() as session:
            agent = await session.scalar(
                select(Agent).where(
                    Agent.workspace_id == self.workspace_id,
                    Agent.name == "观察者",
                )
            )
        await AgentService(self.sessions, self.service).set_member(
            workspace, project.id, agent.id, "write", 0
        )
        target = await self.external_rename(project, "未知共享目录")
        (target / "注入.md").write_text("未知", encoding="utf-8")
        self.assertEqual(await self.candidates(project), [])
        self.assertFalse(path_exists(project.root_path))
        with self.assertRaises(ProjectStorageMissing):
            await self.service.project_root(workspace, await self.project(project.id))
        async with self.sessions() as session:
            grant = await session.scalar(
                select(ProjectAgentGrant).where(
                    ProjectAgentGrant.project_id == project.id,
                    ProjectAgentGrant.agent_id == agent.id,
                )
            )
        self.assertIsNotNone(grant)
        self.assertIsNone(grant.revoked_at)
        self.assertEqual(read_text_file(target / "注入.md"), "未知")


class ReassociationApiContractTests(ReassociationBase):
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

    async def test_candidate_list_and_reassociate_contract_forbids_raw_paths(self):
        project = await self.create("接口项目")
        target = await self.external_rename(project, "接口候选")
        patches = (
            patch.object(project_api, "project_service", new=self.service),
            patch.object(
                project_api,
                "user_workspace",
                new=AsyncMock(return_value=self.workspace_obj),
            ),
        )
        with patches[0], patches[1]:
            async with await self.api_client() as client:
                listed = await client.get(
                    f"/api/workspace/projects/{project.id}/reassociation-candidates"
                )
                self.assertEqual(listed.status_code, 200, listed.text)
                body = listed.json()
                self.assertEqual(len(body["candidates"]), 1)
                candidate = body["candidates"][0]
                self.assertEqual(candidate["name"], "接口候选")
                self.assertNotIn(str(self.root), listed.text)
                self.assertNotIn("root_path", listed.text)
                self.assertNotIn("path", listed.text)
                candidate_id = candidate["candidate_id"]
                raw_path = await client.post(
                    f"/api/workspace/projects/{project.id}/reassociate",
                    json={
                        "candidate_id": candidate_id,
                        "path": str(target),
                        "expected_version": 0,
                        "request_id": str(uuid4()),
                    },
                )
                self.assertEqual(raw_path.status_code, 422)
                request_id = str(uuid4())
                payload = {
                    "candidate_id": candidate_id,
                    "expected_version": 0,
                    "request_id": request_id,
                }
                response = await client.post(
                    f"/api/workspace/projects/{project.id}/reassociate",
                    json=payload,
                )
                self.assertEqual(response.status_code, 200, response.text)
                first = response.json()
                self.assertEqual(first["id"], project.id)
                self.assertEqual(first["revision"], 1)
                self.assertNotIn("root_path", first)
                self.assertNotIn("path", first)
                replay = await client.post(
                    f"/api/workspace/projects/{project.id}/reassociate",
                    json=payload,
                )
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), first)


class OwnershipEvidenceHookTests(ReassociationBase):
    async def evidence(self, project_id):
        from memora.infrastructure.db.models import ProjectOwnershipEvidence

        async with self.sessions() as session:
            return await session.get(
                ProjectOwnershipEvidence, (self.workspace_id, project_id)
            )

    async def test_initial_and_human_note_writes_capture_evidence_but_reads_do_not(
        self,
    ):
        from contextlib import asynccontextmanager

        from memora.api import notes as note_api
        from memora.api.dependencies import ProjectAccess
        from memora.schemas import NoteWrite

        workspace = await self.workspace()
        project = await self.create("人工项目")
        root = Path(project.root_path)
        initial = await self.evidence(project.id)
        self.assertIsNotNone(initial)
        self.assertEqual(initial.directory_name, project.directory_name)
        self.assertEqual(initial.manifest, directory_manifest(root))

        @asynccontextmanager
        async def access(user, project_id, action):
            async with self.service.project_gate(project.id):
                yield ProjectAccess(workspace, await self.project(project.id), root)

        user = SimpleNamespace(id=self.owner, email="test@example.com")
        with (
            patch.object(note_api, "project_access", access),
            patch.object(note_api, "projects", self.service),
            patch.object(note_api, "DATA_ROOT", self.root),
        ):
            created = await note_api.create_note(
                NoteWrite(content="由可信入口创建"), "笔记.md", user, project.id
            )
            saved = await self.evidence(project.id)
            self.assertEqual(saved.manifest, directory_manifest(root))
            self.assertIn("笔记.md", saved.manifest)

            (root / "外部写入.md").write_text("外部内容", encoding="utf-8")
            before_read = (await self.evidence(project.id)).manifest
            read = await note_api.read_note("笔记.md", user, project.id)
            self.assertEqual(read["content"], "由可信入口创建")
            self.assertEqual((await self.evidence(project.id)).manifest, before_read)

            updated = await note_api.update_note(
                "笔记.md",
                NoteWrite(
                    content="通过可信入口更新", expected_sha256=created["sha256"]
                ),
                user,
                project.id,
            )
            self.assertTrue(updated)
            self.assertEqual(read_text_file(root / "笔记.md"), "通过可信入口更新")
            after_update = await self.evidence(project.id)
            self.assertEqual(after_update.manifest, directory_manifest(root))
            self.assertIn("外部写入.md", after_update.manifest)

        target = await self.external_rename(project, "含证据改名")
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], [target.name])

    async def test_ownership_evidence_refresh_rejects_other_workspace(self):
        project = await self.create("证据隔离")
        before = (await self.evidence(project.id)).manifest
        (Path(project.root_path) / "外部新增.md").write_text(
            "合成内容", encoding="utf-8"
        )
        self.assertFalse(
            await self.service.refresh_ownership_evidence(str(uuid4()), project.id)
        )
        self.assertEqual((await self.evidence(project.id)).manifest, before)
        self.assertTrue(
            await self.service.refresh_ownership_evidence(
                project.workspace_id, project.id
            )
        )
        self.assertNotEqual((await self.evidence(project.id)).manifest, before)

    async def test_agent_writes_refresh_evidence_and_agent_reads_do_not(self):
        from memora.application.agent_memory import AgentMemory

        workspace = await self.workspace()
        project = await self.service.create(
            workspace, "助手", agent_request=str(uuid4())
        )
        root = Path(project.root_path)
        agents = AgentService(self.sessions, self.service)
        credential = await agents.manage(workspace, project.owner_agent_id, "issue")
        actor = await agents.authenticate(credential["token"])
        memory = AgentMemory(agents, actor)
        self.assertEqual(
            (await self.evidence(project.id)).manifest, directory_manifest(root)
        )

        created = await memory.create(project.id, "agent.md", "Agent 初始")
        self.assertEqual(
            (await self.evidence(project.id)).manifest, directory_manifest(root)
        )
        (root / "外部.md").write_text("外部内容", encoding="utf-8")
        before_read = (await self.evidence(project.id)).manifest
        self.assertEqual(
            await memory.read(project.id, "agent.md"),
            {
                **created,
                "content": "Agent 初始",
            },
        )
        self.assertEqual((await self.evidence(project.id)).manifest, before_read)

        updated = await memory.update(
            project.id, "agent.md", "Agent 更新", created["sha256"]
        )
        self.assertEqual(
            (await self.evidence(project.id)).manifest, directory_manifest(root)
        )
        self.assertIn("外部.md", (await self.evidence(project.id)).manifest)
        await memory.delete(project.id, "agent.md", updated["sha256"])
        after_delete = await self.evidence(project.id)
        self.assertEqual(after_delete.manifest, directory_manifest(root))
        self.assertNotIn("agent.md", after_delete.manifest)

        target = await self.external_rename(project, "Agent 改名")
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], [target.name])


class OwnershipQuarantineTests(ReassociationBase):
    async def test_replaced_directory_is_quarantined_and_never_retrusted(self):
        workspace = await self.workspace()
        project = await self.create("替换目录")
        await self.trusted_write(project)
        root = Path(project.root_path)
        before = (await self.evidence(project.id)).manifest
        await asyncio.to_thread(shutil.rmtree, root)
        await asyncio.to_thread(root.mkdir)
        marker = root / "替身.md"
        marker.write_text("已被替换", encoding="utf-8")
        with patch(
            "memora.application.project_services.ownership.directory_root_identity",
            return_value=(999999, 999999),
        ) as patched_identity:
            body, text = await self.storage_view(workspace)
            self.assertGreaterEqual(patched_identity.call_count, 1)
            entry = next(item for item in body["projects"] if item["id"] == project.id)
            self.assertEqual(entry["directory_status"], "conflict")
            self.assertIn("隔离", entry["hint"])
            self.assertNotIn(str(self.root), text)
            evidence = await self.evidence(project.id)
            self.assertIsNotNone(evidence.quarantined_at)
            self.assertEqual(evidence.quarantine_reason, "directory_replaced")
            self.assertEqual(evidence.manifest, before)
            with self.assertRaises(ProjectQuarantined):
                await self.service.project_root(
                    workspace, await self.project(project.id)
                )
            self.assertFalse(
                await self.service.refresh_ownership_evidence(workspace.id, project.id)
            )
            unchanged = await self.evidence(project.id)
            self.assertEqual(unchanged.manifest, before)
            self.assertEqual(unchanged.quarantined_at, evidence.quarantined_at)
            user = SimpleNamespace(id=self.owner, email="test@example.com")
            with (
                patch("memora.api.dependencies.projects", self.service),
                patch(
                    "memora.api.dependencies.user_workspace",
                    new=AsyncMock(return_value=workspace),
                ),
                self.assertRaises(HTTPException) as caught,
            ):
                async with project_access(user, project.id, Action.WRITE):
                    self.fail("quarantined directory must not grant human access")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("quarantined", caught.exception.detail.lower())
        self.assertEqual(marker.read_text(encoding="utf-8"), "已被替换")
        self.assertEqual(
            await asyncio.to_thread(lambda: list(root.iterdir())), [marker]
        )

    async def test_agent_write_cannot_retrust_replaced_directory(self):
        from memora.application.agent_memory import AgentMemory

        workspace = await self.workspace()
        project = await self.service.create(
            workspace, "隔离助手", agent_request=str(uuid4())
        )
        await self.trusted_write(project)
        root = Path(project.root_path)
        before = (await self.evidence(project.id)).manifest
        await asyncio.to_thread(shutil.rmtree, root)
        await asyncio.to_thread(root.mkdir)
        marker = root / "替身.md"
        marker.write_text("替换内容", encoding="utf-8")
        agents = AgentService(self.sessions, self.service)
        credential = await agents.manage(workspace, project.owner_agent_id, "issue")
        actor = await agents.authenticate(credential["token"])
        memory = AgentMemory(agents, actor)
        with patch(
            "memora.application.project_services.ownership.directory_root_identity",
            return_value=(888888, 888888),
        ) as patched_identity:
            with self.assertRaises(ProjectQuarantined):
                await memory.create(project.id, "agent.md", "不应写入")
            self.assertGreaterEqual(patched_identity.call_count, 1)
            self.assertFalse((root / "agent.md").exists())
            self.assertEqual(marker.read_text(encoding="utf-8"), "替换内容")
            evidence = await self.evidence(project.id)
            self.assertIsNotNone(evidence.quarantined_at)
            self.assertEqual(evidence.manifest, before)
            self.assertFalse(
                await self.service.refresh_ownership_evidence(workspace.id, project.id)
            )


class IndexCheckpointTests(ReassociationBase):
    @staticmethod
    def status_for(
        manifest,
        *,
        phase="idle",
        last_indexed_at="2026-01-01T00:00:00+00:00",
        stage_phase="idle",
        stage_pending=0,
    ):
        files = json.loads(manifest)["files"]
        observed = {
            item["path"]: {"checksum": item["sha256"], "size": item["size"]}
            for item in files
        }
        count = len(observed)
        return {
            "total_files": count,
            "files_on_disk": count,
            "phase": phase,
            "last_indexed_at": last_indexed_at,
            "stages": {
                name: {"phase": stage_phase, "pending": stage_pending}
                for name in ("files", "relations", "embeddings")
            },
            "observed_files": observed,
        }

    async def test_checkpoint_predicate_requires_exact_idle_snapshot(self):
        project = await self.create("检查点项目")
        self.write_note(project, "笔记.md", "检查点")
        manifest = directory_manifest(Path(project.root_path))
        predicate = ProjectService._index_checkpoint_matches
        self.assertTrue(
            predicate(self.status_for(manifest), manifest),
            "idle status matching the manifest must be accepted",
        )
        self.assertFalse(
            predicate(self.status_for(manifest, phase="pending"), manifest)
        )
        self.assertFalse(
            predicate(self.status_for(manifest, last_indexed_at=None), manifest)
        )
        self.assertFalse(
            predicate(self.status_for(manifest, stage_phase="pending"), manifest)
        )
        self.assertFalse(
            predicate(self.status_for(manifest, stage_pending=1), manifest)
        )
        checksum = self.status_for(manifest)
        path = next(iter(checksum["observed_files"]))
        checksum["observed_files"][path]["checksum"] = "0" * 64
        self.assertFalse(predicate(checksum, manifest))
        extra = self.status_for(manifest)
        extra["observed_files"]["未知.md"] = {"checksum": "a" * 64, "size": 1}
        extra["total_files"] = len(extra["observed_files"])
        extra["files_on_disk"] = extra["total_files"]
        self.assertFalse(predicate(extra, manifest))
        mismatch = self.status_for(manifest)
        mismatch["files_on_disk"] += 1
        self.assertFalse(predicate(mismatch, manifest))
        never_with_files = self.status_for(
            manifest, phase="never_indexed", last_indexed_at=None
        )
        self.assertFalse(predicate(never_with_files, manifest))

        empty_root = self.root / "空清单"
        empty_root.mkdir()
        empty_manifest = directory_manifest(empty_root)
        self.assertEqual(json.loads(empty_manifest)["files"], [])
        self.assertTrue(
            predicate(
                self.status_for(
                    empty_manifest, phase="never_indexed", last_indexed_at=None
                ),
                empty_manifest,
            )
        )
        # An idle pass over an empty manifest is also a valid checkpoint even
        # though there is nothing to observe.
        self.assertTrue(predicate(self.status_for(empty_manifest), empty_manifest))

    async def test_bm_metadata_rewrite_waits_for_verified_index_checkpoint(self):
        project = await self.create("引擎改写项目")
        note = self.write_note(project, "笔记.md", "---\ntitle: 原始\n---\n正文")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(
                project.workspace_id, project.id
            )
        )
        old_manifest = (await self.evidence(project.id)).manifest
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            await session.commit()
        note.write_text(
            "---\ntitle: 原始\npermalink: rewritten\n---\n正文",
            encoding="utf-8",
        )
        new_manifest = directory_manifest(Path(project.root_path))
        self.assertNotEqual(old_manifest, new_manifest)
        rows = [(1, external, project.root_path)]
        stale = self.status_for(old_manifest)
        with (
            patch(
                "tests.legacy_engine.running_runtime_url",
                return_value="http://engine",
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: rows,
            ),
            patch(
                "tests.legacy_engine.project_index_status",
                new=AsyncMock(return_value=stale),
            ),
        ):
            for _ in range(2):
                self.assertFalse(
                    await self.service.refresh_ownership_evidence(
                        project.workspace_id, project.id
                    )
                )
                current = await self.evidence(project.id)
                self.assertEqual(current.manifest, old_manifest)
                self.assertIsNotNone(current.pending_checkpoint_at)
        with (
            patch(
                "tests.legacy_engine.running_runtime_url",
                return_value="http://engine",
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: rows,
            ),
            patch(
                "tests.legacy_engine.project_index_status",
                new=AsyncMock(
                    return_value=self.status_for(new_manifest, phase="pending")
                ),
            ),
        ):
            self.assertFalse(
                await self.service.finalize_ownership_checkpoint(
                    project.workspace_id, project.id
                )
            )
            self.assertEqual((await self.evidence(project.id)).manifest, old_manifest)
        with (
            patch(
                "tests.legacy_engine.running_runtime_url",
                return_value="http://engine",
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: rows,
            ),
            patch(
                "tests.legacy_engine.project_index_status",
                new=AsyncMock(return_value=self.status_for(new_manifest)),
            ),
        ):
            await self.service.finalize_pending_checkpoints()
        finalized = await self.evidence(project.id)
        self.assertEqual(finalized.manifest, new_manifest)
        self.assertIsNone(finalized.pending_checkpoint_at)
        target = await self.external_rename(project, "改写后候选")
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], [target.name])

    async def test_offline_created_project_first_index_rewrite_becomes_candidate(self):
        # P1-1: a project created while the engine was offline records evidence
        # at creation with no deferred checkpoint. Basic Memory's first index
        # pass later rewrites Markdown metadata in place. The background
        # reconciler must notice that same-file-set rewrite and, once the index
        # is idle, adopt it -- otherwise the stale evidence yields zero
        # candidates after an external rename.
        project = await self.create("离线创建项目")
        note = self.write_note(project, "笔记.md", "---\ntitle: 原始\n---\n正文")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(
                project.workspace_id, project.id
            )
        )
        snapshot = await self.evidence(project.id)
        self.assertIsNone(snapshot.pending_checkpoint_at)
        old_manifest = snapshot.manifest
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            await session.commit()
        # First index rewrites the front matter but keeps the same file set.
        note.write_text(
            "---\ntitle: 原始\npermalink: rewritten\n---\n正文", encoding="utf-8"
        )
        new_manifest = directory_manifest(Path(project.root_path))
        self.assertNotEqual(old_manifest, new_manifest)
        rows = [(1, external, project.root_path)]
        with (
            patch(
                "tests.legacy_engine.running_runtime_url",
                return_value="http://engine",
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: list(rows),
            ),
            patch(
                "tests.legacy_engine.project_index_status",
                new=AsyncMock(return_value=self.status_for(new_manifest)),
            ),
        ):
            # The reconciler opens a deferred checkpoint without adopting yet.
            await self.service.reconcile_ownership_evidence()
            deferred = await self.evidence(project.id)
            self.assertEqual(deferred.manifest, old_manifest)
            self.assertIsNotNone(deferred.pending_checkpoint_at)
            # Only the idle-index verification adopts the rewritten snapshot.
            await self.service.finalize_pending_checkpoints()
        finalized = await self.evidence(project.id)
        self.assertEqual(finalized.manifest, new_manifest)
        self.assertIsNone(finalized.pending_checkpoint_at)
        target = await self.external_rename(project, "首索引候选")
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], [target.name])

    async def test_offline_engine_never_adopts_deferred_snapshot(self):
        # P1-3 (A): once a checkpoint is deferred, a stopped engine must never
        # finalize it. Offline is not proof that the index is idle over this
        # snapshot, so a deferred rewrite stays pending rather than being
        # promoted to trusted evidence.
        from memora.infrastructure.db.models import ProjectOwnershipEvidence

        project = await self.create("离线定稿项目")
        note = self.write_note(project, "笔记.md", "---\ntitle: 原始\n---\n正文")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(
                project.workspace_id, project.id
            )
        )
        old_manifest = (await self.evidence(project.id)).manifest
        note.write_text(
            "---\ntitle: 原始\npermalink: rewritten\n---\n正文", encoding="utf-8"
        )
        async with self.sessions() as session:
            row = await session.get(
                ProjectOwnershipEvidence, (self.workspace_id, project.id)
            )
            row.pending_checkpoint_at = datetime.now(UTC)
            await session.commit()
        with patch("tests.legacy_engine.running_runtime_url", return_value=None):
            self.assertFalse(
                await self.service.finalize_ownership_checkpoint(
                    project.workspace_id, project.id
                )
            )
        unchanged = await self.evidence(project.id)
        self.assertEqual(unchanged.manifest, old_manifest)
        self.assertIsNotNone(unchanged.pending_checkpoint_at)

    async def test_checkpoint_rejects_manifest_file_absent_from_observed(self):
        # P1-3 (B): the observed snapshot must be exactly the recorded file set.
        # A manifest that records a file the engine never reported means the
        # evidence holds content the directory no longer contains, so it cannot
        # be adopted.
        project = await self.create("缺观测文件项目")
        self.write_note(project, "a.md", "A")
        self.write_note(project, "b.md", "B")
        manifest = directory_manifest(Path(project.root_path))
        self.assertEqual(len(json.loads(manifest)["files"]), 2)
        status = self.status_for(manifest)
        dropped = next(iter(status["observed_files"]))
        del status["observed_files"][dropped]
        status["total_files"] = len(status["observed_files"])
        status["files_on_disk"] = status["total_files"]
        self.assertFalse(ProjectService._index_checkpoint_matches(status, manifest))

    async def test_added_file_while_stopped_is_not_folded_into_evidence(self):
        # P1-3 negative: an unknown file appearing while the engine was stopped
        # was never captured at a trusted checkpoint. The reconciler must not
        # fold it into the trusted evidence, even when the engine later reports
        # a fully idle index over that changed directory.
        project = await self.create("停引擎加文件项目")
        self.write_note(project, "笔记.md", "合成笔记")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(
                project.workspace_id, project.id
            )
        )
        old_manifest = (await self.evidence(project.id)).manifest
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            await session.commit()
        self.write_note(project, "未知.md", "未知内容")
        changed_manifest = directory_manifest(Path(project.root_path))
        self.assertNotEqual(old_manifest, changed_manifest)
        rows = [(1, external, project.root_path)]
        with (
            patch(
                "tests.legacy_engine.running_runtime_url",
                return_value="http://engine",
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: list(rows),
            ),
            patch(
                "tests.legacy_engine.project_index_status",
                new=AsyncMock(return_value=self.status_for(changed_manifest)),
            ),
        ):
            await self.service.reconcile_ownership_evidence()
            await self.service.finalize_pending_checkpoints()
        current = await self.evidence(project.id)
        self.assertEqual(current.manifest, old_manifest)
        self.assertIsNone(current.pending_checkpoint_at)


class EngineStartGateTests(ReassociationBase):
    async def test_engine_start_refuses_when_another_registered_path_is_missing(self):
        # P1-2: two registered projects are externally renamed at once. While
        # reassociating one, publication keeps the other's entry at its now
        # missing path to preserve its upstream UUID -- but the engine must not
        # start, or Basic Memory would recreate that directory from scratch.
        from memora.api import dependencies as dependency_module

        first = await self.create("甲项目")
        await self.trusted_write(first)
        second = await self.create("乙项目")
        await self.trusted_write(second)
        first_target = await self.external_rename(first, "甲候选")
        second_target = await self.external_rename(second, "乙候选")
        first = await self.project(first.id)
        second = await self.project(second.id)
        workspace = await self.workspace()
        # Match the storage the engine mode actually starts from (shared vs
        # per-user), so the test exercises whichever config holds the registry.
        storage = self.service.storage(workspace)
        # The registry still points at the missing original directories.
        self.assertIn(registry_key(first.root_path), await self.config_paths())
        self.assertIn(registry_key(second.root_path), await self.config_paths())
        self.assertFalse(path_exists(first.root_path))
        self.assertFalse(path_exists(second.root_path))
        with (
            patch.object(dependency_module, "projects", new=self.service),
            self.service.publication_scope({first.id}),
            self.assertLogs("memora.application.projects", level="WARNING") as logs,
        ):
            # Publication preserves both entries but refuses to hand the start
            # gate a missing registered path.
            self.assertFalse(await dependency_module.publish_before_start(storage))
        joined_logs = "\n".join(logs.output)
        self.assertIn("missing", joined_logs)
        self.assertNotIn(first.root_path, joined_logs)
        self.assertNotIn(second.root_path, joined_logs)
        self.assertNotIn(str(self.root), joined_logs)
        self.assertTrue(first.id in joined_logs or second.id in joined_logs)
        # The two entries are preserved at their missing paths -- that is
        # exactly what the start gate refuses. Their presence proves the
        # refusal comes from the registered project paths, not from a synthetic
        # placeholder that Basic Memory would seed on its own.
        preserved_paths = await self.config_paths()
        self.assertIn(registry_key(first.root_path), preserved_paths)
        self.assertIn(registry_key(second.root_path), preserved_paths)
        self.assertNotIn(registry_key(str(storage.placeholder_dir)), preserved_paths)
        # The engine never spawned: neither missing directory was recreated and
        # the reassociation targets still hold the original content.
        self.assertFalse(path_exists(first.root_path))
        self.assertFalse(path_exists(second.root_path))
        self.assertEqual(read_text_file(first_target / "笔记.md"), "合成笔记")
        self.assertEqual(read_text_file(second_target / "笔记.md"), "合成笔记")

    async def test_engine_start_safe_rejects_symlinked_registered_path(self):
        # A registered project path replaced by a symlink is just as unsafe to
        # start over: Basic Memory would follow it and write outside the
        # workspace. The start gate must refuse.
        project = await self.create("链接项目")
        await self.trusted_write(project)
        project = await self.project(project.id)
        workspace = await self.workspace()
        storage = self.service.storage(workspace)
        original = Path(project.root_path)
        moved = original.with_name("链接真身")
        await asyncio.to_thread(os.rename, original, moved)
        try:
            await asyncio.to_thread(
                os.symlink, moved, original, target_is_directory=True
            )
        except (OSError, NotImplementedError):
            self.skipTest("当前平台不支持创建符号链接")
        self.assertTrue(await asyncio.to_thread(original.is_symlink))
        with self.assertLogs("memora.application.projects", level="WARNING") as logs:
            self.assertFalse(await self.service.engine_start_safe(storage))
        joined_logs = "\n".join(logs.output)
        self.assertIn(project.id, joined_logs)
        self.assertIn("symlink", joined_logs)
        self.assertNotIn(str(original), joined_logs)
        self.assertNotIn(str(moved), joined_logs)
        self.assertNotIn(str(self.root), joined_logs)

    async def test_engine_start_safe_symlink_refusal_omits_absolute_path(self):
        # Verify the symlink refusal and log sanitization path even on hosts
        # where creating real symlinks requires elevated privileges.
        project = await self.create("链接脱敏")
        await self.trusted_write(project)
        project = await self.project(project.id)
        workspace = await self.workspace()
        storage = self.service.storage(workspace)
        original = Path(project.root_path)
        target_key = registry_key(str(original))
        real_is_symlink = Path.is_symlink

        def fake_is_symlink(path: Path) -> bool:
            try:
                if registry_key(str(path)) == target_key:
                    return True
            except (OSError, RuntimeError):
                pass
            return real_is_symlink(path)

        with (
            patch.object(
                Path, "is_symlink", autospec=True, side_effect=fake_is_symlink
            ),
            self.assertLogs("memora.application.projects", level="WARNING") as logs,
        ):
            self.assertFalse(await self.service.engine_start_safe(storage))
        joined_logs = "\n".join(logs.output)
        self.assertIn(project.id, joined_logs)
        self.assertIn("symlink", joined_logs)
        self.assertNotIn(str(original), joined_logs)
        self.assertNotIn(str(self.root), joined_logs)
        self.assertNotIn(project.name, joined_logs)

    async def test_indexed_search_logs_sanitized_reason_on_registry_mismatch(self):
        from memora.application.search import indexed_search

        project = await self.create("检索诊断")
        await self.trusted_write(project)
        workspace = await self.workspace()
        expected = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=expected)
            )
            await session.commit()
        project = await self.project(project.id)
        from memora.domain.engine import EngineBindingMismatchError

        with (
            patch.object(
                self.service.engine.search,
                "search",
                new=AsyncMock(side_effect=EngineBindingMismatchError("mismatch")),
            ),
            self.assertLogs("memora.application.search", level="WARNING") as logs,
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await indexed_search(
                self.service,
                workspace,
                [project],
                "secretquery",
                "indexed",
                scoped=True,
            )
        joined_logs = "\n".join(logs.output)
        self.assertIn(project.id, joined_logs)
        self.assertIn("binding_mismatch", joined_logs)
        self.assertNotIn(project.root_path, joined_logs)
        self.assertNotIn("secretquery", joined_logs)

    async def test_uncoordinated_start_defers_for_pending_bound_task_without_rewriting_config(
        self,
    ):
        from memora.api import dependencies as dependency_module
        from memora.application.indexing import IndexService
        from memora.domain.projects import directory_key
        from memora.infrastructure.project_storage import SharedEngineStorage

        first = await self.create("待恢复甲")
        await self.trusted_write(first)
        second = await self.create("已完成乙")
        await self.trusted_write(second)
        external_first = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == first.id)
                .values(memory_project_id=external_first)
            )
            await session.commit()
        first = await self.project(first.id)
        second = await self.project(second.id)
        target_first = await self.external_rename(first, "甲新目录")
        workspace = await self.workspace()
        user_storage = self.service.user_storage(workspace)
        shared_storage = SharedEngineStorage.for_root(self.root)
        # Seed a committed reassociation task for `first` carrying its original UUID.
        manifest = directory_manifest(target_first)
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == first.id)
                .values(
                    directory_name=target_first.name,
                    directory_key=directory_key(target_first.name),
                    root_path=str(target_first),
                    memory_project_id=None,
                    revision=1,
                )
            )
            session.add(
                ProjectRenameTask(
                    workspace_id=workspace.id,
                    project_id=first.id,
                    request_id=str(uuid4()),
                    operation="reassociate",
                    source_name=first.name,
                    target_name=first.name,
                    source_directory=first.directory_name or "",
                    target_directory=target_first.name,
                    source_memory_project_id=external_first,
                    move_directory=False,
                    expected_revision=0,
                    applied_revision=1,
                    stage="committed",
                    manifest=manifest,
                )
            )
            await session.commit()
        before_paths = await self.config_paths(workspace)
        self.assertIn(registry_key(first.root_path), before_paths)
        self.assertIn(registry_key(second.root_path), before_paths)

        with (
            patch.object(dependency_module, "projects", new=self.service),
            patch.object(
                self.service, "publish_workspace_for_startup", new=AsyncMock()
            ) as publish_workspace,
            patch.object(
                self.service, "publish_shared_for_startup", new=AsyncMock()
            ) as publish_shared,
        ):
            # Both user and shared uncoordinated starts defer BEFORE rewriting config.
            self.assertFalse(await dependency_module.publish_before_start(user_storage))
            self.assertFalse(
                await dependency_module.publish_before_start(shared_storage)
            )
            publish_workspace.assert_not_awaited()
            publish_shared.assert_not_awaited()

        # Config still holds the exact pre-check entries (no premature pruning).
        self.assertEqual(await self.config_paths(workspace), before_paths)

        # Direct _publish_all without include scope also preserves the bound entry
        # when its recorded directory is still safe (missing or matching identity).
        from memora.infrastructure.runtime.layout import shared_engine

        with self.assertLogs("memora.application.projects", level="WARNING") as logs:
            self.assertTrue(
                await self.service._publish_all([workspace], shared=shared_engine())
            )
            # Emit one benign warning so assertLogs never fails on the clean happy path.
            import logging

            logging.getLogger("memora.application.projects").warning("check")
        self.assertNotIn("暂不登记到引擎", "\n".join(logs.output))
        self.assertIn(registry_key(first.root_path), await self.config_paths(workspace))

        # Coordinated publication scope is still permitted to proceed.
        with (
            patch.object(dependency_module, "projects", new=self.service),
            self.service.publication_scope({first.id}),
        ):
            self.assertTrue(await dependency_module.publish_before_start(user_storage))

        # Background retry tick defers shared engine startup while bound task is pending.
        index = IndexService.__new__(IndexService)
        index.root = self.root
        index.projects = self.service
        with (
            patch("memora.application.indexing.shared_engine", return_value=True),
            patch(
                "memora.manager.runtime_active",
                return_value=False,
            ),
            patch(
                "memora.manager.index_claimed",
                return_value=False,
            ),
            patch.object(
                index.engine.runtime,
                "ensure_ready",
                new=AsyncMock(),
            ) as ensure_server,
            patch.object(self.service, "reconcile_ownership_evidence", new=AsyncMock()),
            patch.object(self.service, "finalize_pending_checkpoints", new=AsyncMock()),
            patch.object(self.service, "sync_active", new=AsyncMock()),
        ):
            await index._retry_registry_once()
            ensure_server.assert_not_awaited()

            # Once the task completes, the next background cycle may start normally.
            async with self.sessions() as session:
                await session.execute(
                    update(ProjectRenameTask)
                    .where(ProjectRenameTask.project_id == first.id)
                    .values(stage="completed")
                )
                await session.commit()
            await index._retry_registry_once()
            ensure_server.assert_awaited_once()

    async def test_blocked_binding_no_longer_gates_engine_start_or_peer_sync(self):
        # A blocked relocation task can never auto-recover, so it must not hold
        # the shared engine's start gate shut, nor veto an unrelated workspace's
        # ordinary sync. Its own upstream UUID protection must still apply while
        # a recoverable (committed) task is pending.
        from memora.api import dependencies as dependency_module
        from memora.infrastructure.project_storage import SharedEngineStorage

        blocked = await self.create("阻塞甲")
        await self.trusted_write(blocked)
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == blocked.id)
                .values(memory_project_id=external)
            )
            session.add(
                ProjectRenameTask(
                    workspace_id=self.workspace_id,
                    project_id=blocked.id,
                    request_id=str(uuid4()),
                    operation="reassociate",
                    source_name=blocked.name,
                    target_name=blocked.name,
                    source_directory=blocked.directory_name or "",
                    target_directory=blocked.directory_name or "",
                    source_memory_project_id=external,
                    move_directory=False,
                    expected_revision=0,
                    applied_revision=blocked.revision,
                    stage="blocked",
                )
            )
            await session.commit()
        storage = SharedEngineStorage.for_root(self.root)

        # A still-recoverable bound task must keep gating startup so Basic Memory
        # never rewrites the registry while a UUID is mid-recovery.
        async with self.sessions() as session:
            await session.execute(
                update(ProjectRenameTask)
                .where(ProjectRenameTask.project_id == blocked.id)
                .values(stage="committed")
            )
            await session.commit()
        self.assertTrue(await self.service.has_pending_relocation_bindings(storage))
        with (
            patch.object(dependency_module, "projects", new=self.service),
            patch.object(
                self.service, "publish_shared_for_startup", new=AsyncMock()
            ) as publish_shared,
        ):
            self.assertFalse(await dependency_module.publish_before_start(storage))
            publish_shared.assert_not_awaited()

        # A blocked bound task is isolated rather than a startup gate: the engine
        # may start and ordinary publication still proceeds, preserving its entry.
        async with self.sessions() as session:
            await session.execute(
                update(ProjectRenameTask)
                .where(ProjectRenameTask.project_id == blocked.id)
                .values(stage="blocked")
            )
            await session.commit()
        self.assertFalse(await self.service.has_pending_relocation_bindings(storage))
        with (
            patch.object(dependency_module, "projects", new=self.service),
            patch.object(
                self.service,
                "publish_shared_for_startup",
                new=AsyncMock(return_value=True),
            ) as publish_shared,
        ):
            self.assertTrue(await dependency_module.publish_before_start(storage))
            publish_shared.assert_awaited_once()

        # In shared mode another workspace's blocked task must not defer a healthy
        # workspace's ordinary sync, and the blocked project's own workspace still
        # syncs its other projects instead of stalling on the blocked task.
        other_owner = str(uuid4())
        other_workspace = Workspace(
            id=str(uuid4()),
            owner_id=other_owner,
            data_dir=str(self.root / "users" / other_owner),
        )
        async with self.sessions.begin() as session:
            session.add(other_workspace)
        await self.service.create(other_workspace, "健康乙")
        with (
            patch("memora.application.projects.shared_engine", return_value=True),
            patch.object(
                self.service, "_synchronize_locked", new=AsyncMock(return_value=True)
            ) as sync_locked,
        ):
            self.assertTrue(await self.service.synchronize(other_workspace))
            self.assertEqual(sync_locked.await_count, 1)
            sync_locked.reset_mock()
            self.assertTrue(await self.service.synchronize(await self.workspace()))
            self.assertEqual(sync_locked.await_count, 1)


class SharedModeIndependenceTests(ReassociationBase):
    async def _committed_task(self, workspace, project):
        async with self.sessions() as session:
            current = await session.scalar(
                select(Project).where(Project.id == project.id)
            )
            task = ProjectRenameTask(
                workspace_id=workspace.id,
                project_id=current.id,
                request_id=str(uuid4()),
                source_name=current.name,
                target_name=current.name,
                source_directory=current.directory_name,
                target_directory=current.directory_name,
                move_directory=True,
                expected_revision=current.revision,
                stage="committed",
                manifest=directory_manifest(Path(current.root_path)),
            )
            session.add(task)
            await session.commit()
        return task

    async def _stage(self, workspace_id, project_id):
        async with self.sessions() as session:
            return await session.scalar(
                select(ProjectRenameTask.stage).where(
                    ProjectRenameTask.workspace_id == workspace_id,
                    ProjectRenameTask.project_id == project_id,
                )
            )

    async def test_shared_mode_workspace_recovers_its_own_task_despite_peer_pending(
        self,
    ):
        # P1-4: in shared engine mode one owner's unfinished recovery task must
        # not block another owner from processing its own task. The old guard
        # (`any(task.workspace_id != workspace.id ...)` over the whole pending
        # set) returned False for every workspace, freezing all recovery.
        first = await self.create("甲项目")
        await self.trusted_write(first)
        other_owner = str(uuid4())
        other_workspace = Workspace(
            id=str(uuid4()),
            owner_id=other_owner,
            data_dir=str(self.root / "users" / other_owner),
            sync_pending=True,
        )
        async with self.sessions.begin() as session:
            session.add(other_workspace)
        other_project = await self.service.create(other_workspace, "乙项目")
        await self.trusted_write(other_project)
        await self._committed_task(await self.workspace(), first)
        await self._committed_task(other_workspace, other_project)

        finished: list[str] = []

        async def finish(workspace, task):
            finished.append(task.project_id)
            async with self.sessions() as session:
                row = await session.scalar(
                    select(ProjectRenameTask).where(
                        ProjectRenameTask.workspace_id == workspace.id,
                        ProjectRenameTask.project_id == task.project_id,
                    )
                )
                row.stage = "completed"
                await session.commit()
            return True

        with (
            patch("memora.application.projects.shared_engine", return_value=True),
            patch.object(self.service, "_finish_committed_task", side_effect=finish),
        ):
            self.assertTrue(await self.service.synchronize(await self.workspace()))
        # This workspace finished only its own task...
        self.assertEqual(finished, [first.id])
        self.assertEqual(await self._stage(self.workspace_id, first.id), "completed")
        # ...while the other workspace's task is untouched, its registration
        # preserved for that owner's own recovery pass.
        self.assertEqual(
            await self._stage(other_workspace.id, other_project.id), "committed"
        )


class CoordinatedRecoveryTests(ReassociationBase):
    async def test_multiple_bound_missing_projects_keep_uuids_and_recover_together(
        self,
    ):
        first = await self.create("甲项目")
        await self.trusted_write(first)
        second = await self.create("乙项目")
        await self.trusted_write(second)
        external_first = str(uuid4())
        external_second = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == first.id)
                .values(memory_project_id=external_first)
            )
            await session.execute(
                update(Project)
                .where(Project.id == second.id)
                .values(memory_project_id=external_second)
            )
            await session.commit()
        first = await self.project(first.id)
        second = await self.project(second.id)
        target_first = await self.external_rename(first, "甲候选")
        target_second = await self.external_rename(second, "乙候选")
        rows = [
            (1, external_first, first.root_path),
            (2, external_second, second.root_path),
        ]
        candidates = {}
        for item in (first, second):
            listed = await self.candidates(item)
            self.assertEqual(len(listed), 1)
            candidates[item.id] = listed[0]["candidate_id"]
        request_first = str(uuid4())
        request_second = str(uuid4())
        with (
            patch("tests.legacy_engine.runtime_active", return_value=False),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: list(rows),
            ),
            patch(
                "tests.legacy_engine.update_project_path",
                new=AsyncMock(),
            ) as update_path,
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()),
        ):
            for item, request_id in (
                (first, request_first),
                (second, request_second),
            ):
                with self.assertRaises(ProjectRegistryUnavailable):
                    await self.reassociate(
                        item.id, candidates[item.id], request_id=request_id
                    )
            update_path.assert_not_awaited()
        self.assertEqual(
            (await self.task(request_first)).source_memory_project_id,
            external_first,
        )
        self.assertEqual(
            (await self.task(request_second)).source_memory_project_id,
            external_second,
        )
        configured = await self.config_paths()
        self.assertLessEqual(
            {registry_key(str(target_first)), registry_key(str(target_second))},
            configured,
        )

        service = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        )
        external_by_project = {
            first.id: external_first,
            second.id: external_second,
        }

        async def apply_path(url, external, path):
            self.assertEqual(url, "http://engine")
            for index, (internal, existing, _) in enumerate(rows):
                if existing == external:
                    rows[index] = (internal, existing, str(path))
                    break
            else:
                self.fail(f"unknown external ID {external}")

        async def resolve(workspace, item):
            return external_by_project[item.id]

        with (
            patch("tests.legacy_engine.runtime_active", return_value=True),
            patch.object(
                service.engine.runtime,
                "_runtime_ensure",
                new=AsyncMock(return_value={"running": True, "url": "http://engine"}),
            ),
            patch(
                "tests.legacy_engine.read_project_registry",
                side_effect=lambda *_: list(rows),
            ),
            patch(
                "tests.legacy_engine.update_project_path",
                side_effect=apply_path,
            ) as update_path,
            patch("tests.legacy_engine.sync_registry", new=AsyncMock()) as sync,
            patch.object(
                service,
                "resolve_memory_id",
                new=AsyncMock(side_effect=resolve),
            ),
        ):
            self.assertTrue(await service.synchronize(await self.workspace()))
        self.assertEqual(update_path.await_count, 2)
        self.assertEqual(sync.await_count, 2)
        for request_id, item, external, target in (
            (request_first, first, external_first, target_first),
            (request_second, second, external_second, target_second),
        ):
            task = await self.task(request_id)
            self.assertEqual(task.stage, "completed")
            self.assertEqual(task.source_memory_project_id, external)
            restored = await self.project(item.id)
            self.assertEqual(restored.memory_project_id, external)
            self.assertEqual(restored.directory_name, target.name)
            self.assertEqual(Path(restored.root_path), target)
        self.assertEqual(
            {item[1]: item[2] for item in rows},
            {
                external_first: str(target_first),
                external_second: str(target_second),
            },
        )
        configured = await self.config_paths()
        self.assertLessEqual(
            {registry_key(str(target_first)), registry_key(str(target_second))},
            configured,
        )
        self.assertFalse((await self.workspace()).sync_pending)


class NullSourceRecoveryTests(ReassociationBase):
    async def test_committed_tasks_without_source_binding_recover_and_show_in_storage(
        self,
    ):
        first = await self.create("未绑定甲")
        await self.trusted_write(first)
        second = await self.create("未绑定乙")
        await self.trusted_write(second)
        target_first = await self.external_rename(first, "未绑定甲候选")
        target_second = await self.external_rename(second, "未绑定乙候选")
        first_candidate = (await self.candidates(first))[0]
        second_candidate = (await self.candidates(second))[0]
        requests = {}
        with (
            patch("tests.legacy_engine.runtime_active", return_value=False),
            patch(
                "memora.infrastructure.engines.basic_memory.config_store.BasicMemoryConfigStore.sync_project_registry",
                new=AsyncMock(side_effect=OSError),
            ),
        ):
            for item, candidate in (
                (first, first_candidate),
                (second, second_candidate),
            ):
                request_id = str(uuid4())
                requests[item.id] = request_id
                with self.assertRaises(ProjectRegistryUnavailable):
                    await self.reassociate(
                        item.id, candidate["candidate_id"], request_id=request_id
                    )
        for item, request_id in (
            (first, requests[first.id]),
            (second, requests[second.id]),
        ):
            task = await self.task(request_id)
            self.assertEqual(task.operation, "reassociate")
            self.assertEqual(task.stage, "committed")
            self.assertIsNone(task.source_memory_project_id)
            self.assertEqual(
                (await self.project(item.id)).directory_name,
                task.target_directory,
            )
        body, text = await self.storage_view()
        entries = {item["id"]: item for item in body["projects"]}
        for item in (first, second):
            entry = entries[item.id]
            self.assertEqual(
                entry["task"],
                {
                    "operation": "reassociate",
                    "stage": "committed",
                    "retryable": True,
                },
            )
        self.assertNotIn(str(self.root), text)

        service = ProjectService(
            self.sessions, self.root, engine=compat_engine(self.root, self.runtime)
        )
        with patch("tests.legacy_engine.runtime_active", return_value=False):
            self.assertTrue(await service.synchronize(await self.workspace()))
        for item, request_id in (
            (first, requests[first.id]),
            (second, requests[second.id]),
        ):
            task = await self.task(request_id)
            self.assertEqual(task.stage, "completed")
            self.assertEqual(
                (await self.project(item.id)).directory_name,
                task.target_directory,
            )
        configured = await self.config_paths()
        self.assertLessEqual(
            {
                registry_key(str(target_first)),
                registry_key(str(target_second)),
            },
            configured,
        )
        body, _ = await self.storage_view()
        entries = {item["id"]: item for item in body["projects"]}
        for item in (first, second):
            self.assertEqual(entries[item.id]["directory_status"], "ready")
            self.assertIsNone(entries[item.id]["task"])


class CaseOnlyReassociationTests(ReassociationBase):
    async def test_external_case_only_rename_is_missing_and_recovers_without_path_leak(
        self,
    ):
        from memora.api.dependencies import MISSING_DIRECTORY_HINT

        workspace = await self.workspace()
        project = await self.create("Reports")
        await self.trusted_write(project)
        root = Path(project.root_path)
        temporary = root.with_name("Reports-external-temp")
        target = root.with_name("REPORTS")
        await asyncio.to_thread(os.rename, root, temporary)
        await asyncio.to_thread(os.rename, temporary, target)
        storage = self.service.user_storage(workspace)
        self.assertEqual(
            await asyncio.to_thread(
                project_directory_state, storage, project.directory_name
            ),
            "missing",
        )
        body, text = await self.storage_view(workspace)
        entry = next(item for item in body["projects"] if item["id"] == project.id)
        self.assertEqual(entry["directory_status"], "missing")
        self.assertEqual(entry["hint"], MISSING_DIRECTORY_HINT)
        self.assertIsNone(entry["task"])
        self.assertNotIn(str(self.root), text)
        listed = await self.candidates(project)
        self.assertEqual([item["name"] for item in listed], ["REPORTS"])
        updated = await self.reassociate(project.id, listed[0]["candidate_id"])
        self.assertEqual(updated.name, "Reports")
        self.assertEqual(updated.directory_name, "REPORTS")
        self.assertEqual(Path(updated.root_path), target)
        self.assertEqual(updated.revision, 1)
        self.assertEqual(read_text_file(target / "笔记.md"), "合成笔记")
        body, text = await self.storage_view(workspace)
        entry = next(item for item in body["projects"] if item["id"] == project.id)
        self.assertEqual(entry["directory_status"], "ready")
        self.assertIn("REPORTS", entry["path"])
        self.assertIsNone(entry["task"])
        self.assertNotIn(str(self.root), text)


if __name__ == "__main__":
    unittest.main()
