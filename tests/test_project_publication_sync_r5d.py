"""Behavioral characterization and contract tests for R5d publication & sync."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memora.api import dependencies as dependency_module
from memora.application.projects import (
    ProjectRegistryUnavailable,
    ProjectService,
    registry_key,
)
from memora.domain.projects import directory_key
from memora.infrastructure.db.models import (
    Base,
    Project,
    ProjectRenameTask,
    User,
    Workspace,
)
from memora.infrastructure.engines.fake import FakeEngine
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    UserStorage,
    directory_manifest,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


class StartupPublicationContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="memora-r5d-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    async def asyncSetUp(self) -> None:
        self.db_engine = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(self.db_engine.dispose)
        async with self.db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.db_engine, expire_on_commit=False)

        self.owner_a = str(uuid4())
        self.ws_a_id = str(uuid4())
        self.owner_b = str(uuid4())
        self.ws_b_id = str(uuid4())
        async with self.sessions() as session:
            for uid, wid, email in (
                (self.owner_a, self.ws_a_id, "a@example.org"),
                (self.owner_b, self.ws_b_id, "b@example.org"),
            ):
                session.add(User(id=uid, email=email, password_hash="unused"))
                session.add(
                    Workspace(
                        id=wid,
                        owner_id=uid,
                        data_dir=str(self.root / "users" / uid),
                    )
                )
            await session.commit()

        self.shared_mode = False
        self.fake = FakeEngine(
            shared_mode_getter=lambda: self.shared_mode
        ).as_knowledge_engine()
        self.service = ProjectService(self.sessions, self.root, engine=self.fake)

    async def _workspace(self, workspace_id: str) -> Workspace:
        async with self.sessions() as session:
            ws = await session.get(Workspace, workspace_id)
            assert ws is not None
            return ws

    async def test_isolated_startup_publishes_only_matching_workspace_and_checks_safety(
        self,
    ) -> None:
        self.shared_mode = False
        ws_a = await self._workspace(self.ws_a_id)
        ws_b = await self._workspace(self.ws_b_id)
        with patch("memora.application.projects.shared_engine", return_value=False):
            proj_a = await self.service.create(ws_a, "甲库")
            proj_b = await self.service.create(ws_b, "乙库")

        storage_a = self.service.user_storage(ws_a)
        scope_a = self.service._scope(ws_a)
        scope_b = self.service._scope(ws_b)

        with patch.object(dependency_module, "projects", self.service):
            self.assertTrue(await dependency_module.publish_before_start(storage_a))

        entries_a = await self.fake.registry.registered_entries_by_path_key(scope_a)
        entries_b = await self.fake.registry.registered_entries_by_path_key(scope_b)
        self.assertIn(registry_key(proj_a.root_path), entries_a)
        self.assertNotIn(registry_key(proj_b.root_path), entries_a)
        self.assertIn(registry_key(proj_b.root_path), entries_b)
        self.assertNotIn(registry_key(proj_a.root_path), entries_b)

        # Non-UserStorage / non-SharedEngineStorage objects pass through safely.
        with patch.object(dependency_module, "projects", self.service):
            self.assertTrue(await dependency_module.publish_before_start(object()))

    async def test_shared_startup_publishes_all_workspaces_and_keeps_empty_main_safe(
        self,
    ) -> None:
        from memora.infrastructure.engines.factory import build_engine

        ws_a = await self._workspace(self.ws_a_id)
        ws_b = await self._workspace(self.ws_b_id)
        real_engine = build_engine(self.root)
        real_service = ProjectService(self.sessions, self.root, engine=real_engine)
        with (
            patch("memora.application.projects.shared_engine", return_value=True),
            patch(
                "memora.infrastructure.runtime.layout.shared_engine", return_value=True
            ),
        ):
            proj_a = await real_service.create(ws_a, "共享甲")
            proj_b = await real_service.create(ws_b, "共享乙")
            await real_service.prepare_engine()

            shared_storage = SharedEngineStorage.for_root(self.root)
            # Shared main_root may be absent before Basic Memory spawns, yet
            # engine_start_safe must permit startup for synthetic main_root.
            if await asyncio.to_thread(shared_storage.main_root.exists):
                await asyncio.to_thread(shared_storage.main_root.rmdir)
            self.assertFalse(await asyncio.to_thread(shared_storage.main_root.exists))

            with patch.object(dependency_module, "projects", real_service):
                self.assertTrue(
                    await dependency_module.publish_before_start(shared_storage)
                )

            shared_scope = real_engine.shared_scope()
            entries = await real_engine.registry.registered_entries_by_path_key(
                shared_scope
            )
            self.assertIn(registry_key(proj_a.root_path), entries)
            self.assertIn(registry_key(proj_b.root_path), entries)
            self.assertIn(registry_key(str(shared_storage.main_root)), entries)

    async def test_startup_refuses_on_pending_bound_task_publish_failure_or_unsafe_path(
        self,
    ) -> None:
        self.shared_mode = False
        ws_a = await self._workspace(self.ws_a_id)
        with patch("memora.application.projects.shared_engine", return_value=False):
            proj_a = await self.service.create(ws_a, "门禁项目")
        storage_a = self.service.user_storage(ws_a)
        shared_storage = SharedEngineStorage.for_root(self.root)
        root_a = Path(proj_a.root_path)
        target_a = root_a.with_name("新门禁目录")
        await asyncio.to_thread(root_a.rename, target_a)
        manifest = await asyncio.to_thread(directory_manifest, target_a)
        external_id = str(uuid4())

        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == proj_a.id)
                .values(
                    directory_name=target_a.name,
                    directory_key=directory_key(target_a.name),
                    root_path=str(target_a),
                    memory_project_id=None,
                    revision=1,
                )
            )
            session.add(
                ProjectRenameTask(
                    workspace_id=ws_a.id,
                    project_id=proj_a.id,
                    request_id=str(uuid4()),
                    operation="reassociate",
                    source_name=proj_a.name,
                    target_name=proj_a.name,
                    source_directory=proj_a.directory_name or "",
                    target_directory=target_a.name,
                    source_memory_project_id=external_id,
                    move_directory=False,
                    expected_revision=0,
                    applied_revision=1,
                    stage="committed",
                    manifest=manifest,
                )
            )
            await session.commit()

        # 1. Uncoordinated startup is refused before publishing in both modes.
        with patch.object(dependency_module, "projects", self.service):
            self.assertFalse(await dependency_module.publish_before_start(storage_a))
            self.assertFalse(
                await dependency_module.publish_before_start(shared_storage)
            )
        self.assertFalse(await asyncio.to_thread(root_a.exists))

        # 2. Coordinated publication_scope allows the verified target to publish.
        with (
            patch.object(dependency_module, "projects", self.service),
            self.service.publication_scope({proj_a.id}),
        ):
            self.assertTrue(await dependency_module.publish_before_start(storage_a))

        # 3. Publication failure refuses startup without proceeding to engine_start_safe.
        async with self.sessions() as session:
            await session.execute(
                update(ProjectRenameTask)
                .where(ProjectRenameTask.project_id == proj_a.id)
                .values(stage="completed")
            )
            await session.commit()

        with (
            patch.object(dependency_module, "projects", self.service),
            patch.object(
                self.fake.registry,
                "publish_projects",
                new=AsyncMock(side_effect=OSError("disk full")),
            ),
            patch.object(
                self.service, "engine_start_safe", new=AsyncMock(return_value=True)
            ) as safe_mock,
        ):
            self.assertFalse(await dependency_module.publish_before_start(storage_a))
            safe_mock.assert_not_awaited()
            self.assertFalse(
                await dependency_module.publish_before_start(shared_storage)
            )
            safe_mock.assert_not_awaited()

        # 4. Post-publication engine_start_safe re-check refuses startup when a
        # preserved registered path is missing, and never recreates the missing dir.
        with patch("memora.application.projects.shared_engine", return_value=False):
            proj_peer = await self.service.create(ws_a, "同行项目")
        await asyncio.to_thread(target_a.rmdir)
        with (
            patch.object(dependency_module, "projects", self.service),
            self.service.publication_scope({proj_peer.id}),
        ):
            self.assertFalse(await dependency_module.publish_before_start(storage_a))
        self.assertFalse(await asyncio.to_thread(target_a.exists))


class SynchronizationContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="memora-r5d-sync-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    async def asyncSetUp(self) -> None:
        self.db_engine = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(self.db_engine.dispose)
        async with self.db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.db_engine, expire_on_commit=False)

        self.owner_a = str(uuid4())
        self.ws_a_id = str(uuid4())
        async with self.sessions() as session:
            session.add(
                User(id=self.owner_a, email="sa@example.org", password_hash="x")
            )
            session.add(
                Workspace(
                    id=self.ws_a_id,
                    owner_id=self.owner_a,
                    data_dir=str(self.root / "users" / self.owner_a),
                )
            )
            await session.commit()

        self.fake = FakeEngine(shared_mode_getter=lambda: True).as_knowledge_engine()
        self.service = ProjectService(self.sessions, self.root, engine=self.fake)

    async def _workspace(self) -> Workspace:
        async with self.sessions() as session:
            ws = await session.get(Workspace, self.ws_a_id)
            assert ws is not None
            return ws

    def test_registry_key_is_single_stateless_function_across_modules(self) -> None:
        import memora.application.project_services as ps_pkg
        import memora.application.project_services.ownership as own_mod
        import memora.application.project_services.publication as pub_mod
        import memora.application.project_services.synchronization as sync_mod
        import memora.application.projects as facade_mod

        self.assertIs(facade_mod.registry_key, ps_pkg.registry_key)
        self.assertIs(own_mod.registry_key, ps_pkg.registry_key)
        self.assertIs(pub_mod.registry_key, ps_pkg.registry_key)
        self.assertIs(sync_mod.registry_key, ps_pkg.registry_key)

    async def test_synchronize_enforces_lock_order_coordinate_workspace_gate_and_cancels_cleanly(
        self,
    ) -> None:
        from contextlib import asynccontextmanager

        ws = await self._workspace()
        with patch("memora.application.projects.shared_engine", return_value=True):
            proj = await self.service.create(ws, "同步锁顺序")

        async with self.sessions() as session:
            session.add(
                ProjectRenameTask(
                    workspace_id=ws.id,
                    project_id=proj.id,
                    request_id=str(uuid4()),
                    operation="reassociate",
                    source_name=proj.name,
                    target_name=proj.name,
                    source_directory=proj.directory_name or "",
                    target_directory=proj.directory_name or "",
                    source_memory_project_id=str(uuid4()),
                    move_directory=False,
                    expected_revision=0,
                    applied_revision=proj.revision,
                    stage="committed",
                )
            )
            await session.commit()

        entry_observations: list[tuple[str, bool, bool]] = []
        entered_finish = asyncio.Event()
        block_forever = asyncio.Event()
        original_ws_lock = self.service.workspace_lock
        original_gate = self.service.project_gate

        class _ObservedLockProxy:
            def __init__(
                self, real_lock: asyncio.Lock, service: ProjectService
            ) -> None:
                self._real = real_lock
                self._service = service

            def locked(self) -> bool:
                return self._real.locked()

            async def __aenter__(self) -> None:
                entry_observations.append(
                    (
                        "workspace_lock_entry",
                        self._service._instance.locked(),
                        self._service._owner is asyncio.current_task(),
                    )
                )
                await self._real.__aenter__()

            async def __aexit__(
                self, exc_type: object, exc: object, tb: object
            ) -> None:
                await self._real.__aexit__(exc_type, exc, tb)  # type: ignore[arg-type]

        def observed_workspace_lock(workspace_id: str) -> asyncio.Lock:
            return _ObservedLockProxy(  # type: ignore[return-value]
                original_ws_lock(workspace_id), self.service
            )

        @asynccontextmanager
        async def observed_project_gate(project_id: str):
            entry_observations.append(
                (
                    "project_gate_entry",
                    self.service._instance.locked(),
                    original_ws_lock(ws.id).locked(),
                )
            )
            async with original_gate(project_id):
                yield

        async def slow_finish(_ws: Workspace, _task: ProjectRenameTask) -> bool:
            entered_finish.set()
            await block_forever.wait()
            return True

        with (
            patch("memora.application.projects.shared_engine", return_value=True),
            patch.object(self.service, "workspace_lock", observed_workspace_lock),
            patch.object(self.service, "project_gate", observed_project_gate),
            patch.object(
                self.service, "_finish_committed_task", side_effect=slow_finish
            ),
        ):
            task = asyncio.create_task(self.service.synchronize(ws))
            await asyncio.wait_for(entered_finish.wait(), timeout=5.0)
            self.assertEqual(
                entry_observations,
                [
                    ("workspace_lock_entry", True, True),
                    ("project_gate_entry", True, True),
                ],
            )
            self.assertTrue(self.service._instance.locked())
            self.assertTrue(original_ws_lock(ws.id).locked())
            self.assertTrue(self.service._project_locks[proj.id].locked())

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertFalse(self.service._instance.locked())
        self.assertIsNone(self.service._owner)
        self.assertFalse(original_ws_lock(ws.id).locked())
        self.assertFalse(self.service._project_locks[proj.id].locked())

    async def test_synchronize_preserves_quarantine_vs_missing_exceptions_and_marks_pending(
        self,
    ) -> None:
        import memora.application.project_services.ownership as ownership_mod
        from memora.application.projects import (
            ProjectQuarantined,
            ProjectStorageMissing,
        )

        ws = await self._workspace()
        with patch("memora.application.projects.shared_engine", return_value=False):
            proj = await self.service.create(ws, "异常区分")
            root = Path(proj.root_path)

            # Clear sync_pending first, then remove directory to verify missing refusal.
            async with self.sessions() as session:
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == ws.id)
                    .values(sync_pending=False)
                )
                await session.commit()
            await asyncio.to_thread(root.rmdir)

            with self.assertRaises(ProjectStorageMissing) as missing_ctx:
                await self.service.synchronize(ws)
            self.assertIs(type(missing_ctx.exception), ProjectStorageMissing)
            self.assertFalse(await asyncio.to_thread(root.exists))
            self.assertTrue((await self._workspace()).sync_pending)

            # Recreate impostor directory: must raise ProjectQuarantined, not downgrade.
            await asyncio.to_thread(root.mkdir)
            async with self.sessions() as session:
                await session.execute(
                    update(Workspace)
                    .where(Workspace.id == ws.id)
                    .values(sync_pending=False)
                )
                await session.commit()

            with patch.object(
                ownership_mod, "directory_root_identity", return_value=(424242, 424242)
            ):
                with self.assertRaises(ProjectQuarantined) as quarantine_ctx:
                    await self.service.synchronize(ws)
                self.assertIs(type(quarantine_ctx.exception), ProjectQuarantined)
            self.assertTrue((await self._workspace()).sync_pending)


class StartupRegistryReadbackTests(unittest.IsolatedAsyncioTestCase):
    """Fault injection against the real config store and registry client."""

    async def _scenario_root(
        self, root: Path
    ) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession], tuple[str, str]]:
        db_engine = create_async_engine(
            f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}"
        )
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(db_engine, expire_on_commit=False)
        owner_a, ws_a_id = str(uuid4()), str(uuid4())
        owner_b, ws_b_id = str(uuid4()), str(uuid4())
        async with sessions() as session:
            for uid, wid, email in (
                (owner_a, ws_a_id, "ra@example.org"),
                (owner_b, ws_b_id, "rb@example.org"),
            ):
                session.add(User(id=uid, email=email, password_hash="unused"))
                session.add(
                    Workspace(
                        id=wid,
                        owner_id=uid,
                        data_dir=str(root / "users" / uid),
                    )
                )
            await session.commit()
        return db_engine, sessions, (ws_a_id, ws_b_id)

    @asynccontextmanager
    async def _scenario(self, prefix: str):
        with tempfile.TemporaryDirectory(prefix=prefix) as temp:
            root = await asyncio.to_thread(Path(temp).resolve)
            db_engine, sessions, ids = await self._scenario_root(root)
            try:
                yield root, sessions, ids
            finally:
                await db_engine.dispose()

    @staticmethod
    async def _workspace(
        sessions: async_sessionmaker[AsyncSession], workspace_id: str
    ) -> Workspace:
        async with sessions() as session:
            ws = await session.get(Workspace, workspace_id)
            assert ws is not None
            return ws

    async def _readback_case(self, *, shared: bool, failure: str) -> None:
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )
        from memora.infrastructure.engines.factory import build_engine

        async with self._scenario("memora-r5d-readback-") as (
            root,
            sessions,
            (ws_a_id, ws_b_id),
        ):
            with (
                patch("memora.application.projects.shared_engine", return_value=shared),
                patch(
                    "memora.infrastructure.runtime.layout.shared_engine",
                    return_value=shared,
                ),
                patch.object(dependency_module, "DATA_ROOT", root),
                ExitStack() as stack,
            ):
                engine = build_engine(root)
                service = ProjectService(sessions, root, engine=engine)
                stack.enter_context(
                    patch.object(dependency_module, "projects", service)
                )
                store = cast(BasicMemoryConfigStore, engine.config)
                registry = cast(BasicMemoryRegistryClient, engine.registry)
                ws_a = await self._workspace(sessions, ws_a_id)
                ws_b = await self._workspace(sessions, ws_b_id)
                proj = await service.create(ws_a, "Review")
                if shared:
                    await service.create(ws_b, "OtherOwner")
                await service.prepare_engine()
                storage = (
                    SharedEngineStorage.for_root(root)
                    if shared
                    else service.user_storage(ws_a)
                )
                scope = (
                    engine.shared_scope()
                    if shared
                    else engine.scope_for_workspace(ws_a)
                )
                project_root = Path(proj.root_path)
                moved = project_root.with_name("renamed")
                original_publish = registry.publish_projects
                original_read = store.read
                events: list[str] = []

                async def at_publish(*args: object, **kwargs: object) -> None:
                    await original_publish(*args, **kwargs)  # type: ignore[arg-type]
                    entries = await registry.registered_entries_by_path_key(scope)
                    self.assertIn(str(project_root), entries.values())
                    if failure in {"missing", "read_error", "plain_file"}:
                        await asyncio.to_thread(project_root.rename, moved)
                    if failure == "missing_config":
                        await asyncio.to_thread(
                            storage.config_file.rename,
                            storage.config_file.with_suffix(".held"),
                        )
                    if failure == "invalid_config":
                        await asyncio.to_thread(
                            storage.config_file.write_bytes, b'{"projects": '
                        )
                    if failure == "plain_file":
                        await asyncio.to_thread(project_root.write_bytes, b"fixture")
                    events.append("published")

                async def read(current: object) -> dict[str, object]:
                    if events and getattr(current, "config_file", None) == (
                        storage.config_file
                    ):
                        events.append("readback")
                        if failure == "read_error":
                            raise PermissionError("transient fixture")
                    return await original_read(current)  # type: ignore[arg-type]

                before_pending_b = (
                    await self._workspace(sessions, ws_b_id)
                ).sync_pending
                with (
                    patch.object(registry, "publish_projects", at_publish),
                    patch.object(store, "read", read),
                ):
                    allowed = await dependency_module.publish_scope_before_start(scope)

                self.assertEqual(events, ["published", "readback"])
                self.assertIs(allowed, failure == "stable")
                moved_out = failure in {"missing", "read_error", "plain_file"}
                self.assertEqual(
                    await asyncio.to_thread(project_root.is_dir), not moved_out
                )
                if moved_out:
                    self.assertTrue(await asyncio.to_thread(moved.is_dir))
                # No unrelated workspace is marked pending by this startup check.
                self.assertEqual(
                    (await self._workspace(sessions, ws_b_id)).sync_pending,
                    before_pending_b,
                )

    async def _blocked_case(self, *, shared: bool, failure: str) -> None:
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )
        from memora.infrastructure.engines.factory import build_engine

        async with self._scenario("memora-r5d-blocked-") as (
            root,
            sessions,
            (ws_a_id, ws_b_id),
        ):
            with (
                patch("memora.application.projects.shared_engine", return_value=shared),
                patch(
                    "memora.infrastructure.runtime.layout.shared_engine",
                    return_value=shared,
                ),
                patch.object(dependency_module, "DATA_ROOT", root),
                ExitStack() as stack,
            ):
                engine = build_engine(root)
                service = ProjectService(sessions, root, engine=engine)
                stack.enter_context(
                    patch.object(dependency_module, "projects", service)
                )
                registry = cast(BasicMemoryRegistryClient, engine.registry)
                ws_a = await self._workspace(sessions, ws_a_id)
                ws_b = await self._workspace(sessions, ws_b_id)
                proj = await service.create(ws_a, "Pending")
                peer = await service.create(ws_a, "Healthy")
                if shared:
                    await service.create(ws_b, "OtherOwner")
                await service.prepare_engine()
                storage = (
                    SharedEngineStorage.for_root(root)
                    if shared
                    else service.user_storage(ws_a)
                )
                scope = (
                    engine.shared_scope()
                    if shared
                    else engine.scope_for_workspace(ws_a)
                )
                original = Path(proj.root_path)
                moved = original.with_name("renamed")
                original_entries = registry.registered_entries_by_path_key
                before = await original_entries(scope)
                self.assertIn(str(original), before.values())
                self.assertIn(str(peer.root_path), before.values())
                await asyncio.to_thread(original.rename, moved)
                manifest = await asyncio.to_thread(directory_manifest, moved)
                external_id = str(uuid4())
                async with sessions() as session:
                    await session.execute(
                        update(Project)
                        .where(Project.id == proj.id)
                        .values(memory_project_id=external_id)
                    )
                    session.add(
                        ProjectRenameTask(
                            workspace_id=ws_a.id,
                            project_id=proj.id,
                            request_id=str(uuid4()),
                            operation="reassociate",
                            source_name=proj.name,
                            target_name=proj.name,
                            source_directory=proj.directory_name or "",
                            target_directory=moved.name,
                            source_memory_project_id=external_id,
                            move_directory=False,
                            expected_revision=0,
                            applied_revision=1,
                            stage="blocked",
                            manifest=manifest,
                        )
                    )
                    await session.commit()
                # prepare_engine may have set both owners pending already.
                async with sessions() as session:
                    await session.execute(
                        update(Workspace)
                        .where(Workspace.id.in_([ws_a_id, ws_b_id]))
                        .values(sync_pending=False)
                    )
                    await session.commit()
                self.assertFalse(
                    (await self._workspace(sessions, ws_a_id)).sync_pending
                )
                self.assertFalse(
                    (await self._workspace(sessions, ws_b_id)).sync_pending
                )
                old_bytes = await asyncio.to_thread(storage.config_file.read_bytes)
                hits: list[object] = []
                publish_calls = 0
                original_publish = registry.publish_projects

                async def entries(current: object) -> dict[str, str]:
                    hits.append(current)
                    if len(hits) == 1 and failure == "blocked_read_error":
                        with patch.object(
                            engine.config,
                            "read",
                            side_effect=PermissionError("transient fixture"),
                        ):
                            return await original_entries(current)  # type: ignore[arg-type]
                    return await original_entries(current)  # type: ignore[arg-type]

                async def count_publish(*args: object, **kwargs: object) -> None:
                    nonlocal publish_calls
                    publish_calls += 1
                    await original_publish(*args, **kwargs)  # type: ignore[arg-type]

                before_pending_b = (
                    await self._workspace(sessions, ws_b_id)
                ).sync_pending
                if failure == "blocked_keys_error":
                    from memora.domain.engine import EngineScope

                    original_keys = registry.registered_path_keys

                    async def fail_keys(current: EngineScope) -> set[str]:
                        hits.append(current)
                        with patch.object(
                            engine.config,
                            "read",
                            side_effect=PermissionError("transient fixture"),
                        ):
                            return await original_keys(current)

                    with (
                        patch.object(registry, "registered_path_keys", fail_keys),
                        patch.object(registry, "publish_projects", count_publish),
                    ):
                        allowed = await dependency_module.publish_scope_before_start(
                            scope
                        )
                    self.assertTrue(hits)
                    self.assertFalse(allowed)
                    self.assertEqual(publish_calls, 0)
                    self.assertEqual(
                        old_bytes,
                        await asyncio.to_thread(storage.config_file.read_bytes),
                    )
                    self.assertTrue(
                        (await self._workspace(sessions, ws_a_id)).sync_pending
                    )
                    self.assertFalse(
                        (await self._workspace(sessions, ws_b_id)).sync_pending
                    )
                    async with sessions() as session:
                        binding = await session.get(Project, proj.id)
                        assert binding is not None
                        self.assertEqual(binding.memory_project_id, external_id)
                        task = await session.scalar(
                            select(ProjectRenameTask).where(
                                ProjectRenameTask.project_id == proj.id
                            )
                        )
                        assert task is not None
                        self.assertEqual(task.stage, "blocked")
                        self.assertEqual(task.source_memory_project_id, external_id)
                    return
                with (
                    patch.object(registry, "registered_entries_by_path_key", entries),
                    patch.object(registry, "publish_projects", count_publish),
                ):
                    allowed = await dependency_module.publish_scope_before_start(scope)

                retained = await original_entries(scope)
                self.assertTrue(hits)
                self.assertIn(str(peer.root_path), retained.values())
                self.assertIn(str(original), retained.values())
                self.assertFalse(allowed)
                if failure == "blocked_read_error":
                    self.assertEqual(publish_calls, 0)
                    self.assertEqual(
                        old_bytes,
                        await asyncio.to_thread(storage.config_file.read_bytes),
                    )
                    self.assertTrue(
                        (await self._workspace(sessions, ws_a_id)).sync_pending
                    )
                    self.assertEqual(
                        (await self._workspace(sessions, ws_b_id)).sync_pending,
                        before_pending_b,
                    )
                    async with sessions() as session:
                        binding = await session.get(Project, proj.id)
                        assert binding is not None
                        self.assertEqual(binding.memory_project_id, external_id)
                        task = await session.scalar(
                            select(ProjectRenameTask).where(
                                ProjectRenameTask.project_id == proj.id
                            )
                        )
                        assert task is not None
                        self.assertEqual(task.stage, "blocked")
                        self.assertEqual(task.source_memory_project_id, external_id)

                    # Recovery: the injected read clears and the missing directory
                    # still refuses startup without dropping the retained entry.
                    with patch.object(
                        registry, "registered_entries_by_path_key", original_entries
                    ):
                        self.assertFalse(
                            await dependency_module.publish_scope_before_start(scope)
                        )
                        self.assertIn(
                            str(original), (await original_entries(scope)).values()
                        )
                        # Once the original directory is restored and the task
                        # resolves, the same startup path can publish again.
                        async with sessions() as session:
                            await session.execute(
                                update(ProjectRenameTask)
                                .where(ProjectRenameTask.project_id == proj.id)
                                .values(stage="completed")
                            )
                            await session.commit()
                        await asyncio.to_thread(moved.rename, original)
                        self.assertTrue(
                            await dependency_module.publish_scope_before_start(scope)
                        )
                        after = await original_entries(scope)
                        self.assertIn(str(original), after.values())
                        self.assertIn(str(peer.root_path), after.values())

    def test_startup_registry_readback_matrix_isolated(self) -> None:
        for failure in (
            "stable",
            "missing",
            "read_error",
            "missing_config",
            "invalid_config",
            "plain_file",
        ):
            with self.subTest(failure=failure):
                asyncio.run(self._readback_case(shared=False, failure=failure))

    def test_startup_registry_readback_matrix_shared(self) -> None:
        for failure in (
            "stable",
            "missing",
            "read_error",
            "missing_config",
            "invalid_config",
            "plain_file",
        ):
            with self.subTest(failure=failure):
                asyncio.run(self._readback_case(shared=True, failure=failure))

    async def test_blocked_registration_read_failure_isolated(self) -> None:
        await self._blocked_case(shared=False, failure="blocked_read_error")

    async def test_blocked_path_key_read_failure_marks_only_owner(self) -> None:
        for shared in (False, True):
            with self.subTest(shared=shared):
                await self._blocked_case(shared=shared, failure="blocked_keys_error")

    async def test_blocked_registration_read_failure_shared(self) -> None:
        await self._blocked_case(shared=True, failure="blocked_read_error")


class RegistryReadbackContractTests(unittest.IsolatedAsyncioTestCase):
    """Adapter and synchronization contracts for unreadable registries."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="memora-r5d-adapter-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def test_adapter_readback_failures_raise_engine_unavailable(self) -> None:
        from memora.domain.engine import (
            EngineDeploymentMode,
            EngineScope,
            EngineUnavailableError,
        )
        from memora.infrastructure.engines.basic_memory.config_store import (
            BasicMemoryConfigStore,
        )
        from memora.infrastructure.engines.basic_memory.registry_client import (
            BasicMemoryRegistryClient,
        )

        store = BasicMemoryConfigStore(self.root)
        client = BasicMemoryRegistryClient(store, data_root=self.root)
        owner, workspace = str(uuid4()), str(uuid4())
        data_dir = str(self.root / "users" / owner)
        storage = UserStorage.for_workspace(self.root, owner, data_dir)
        scope = EngineScope(
            scope_id=workspace,
            mode=EngineDeploymentMode.ISOLATED,
            owner_id=owner,
            workspace_data_dir=data_dir,
        )

        with patch.object(store, "read", side_effect=PermissionError("denied")):
            with self.assertRaises(EngineUnavailableError):
                asyncio.run(client.registered_path_keys(scope))
            with self.assertRaises(EngineUnavailableError):
                asyncio.run(client.registered_entries_by_path_key(scope))

        # Initial publication may have no project map, but post-publication
        # malformed or missing config must never be read as an empty map.
        self.assertEqual(asyncio.run(client.registered_path_keys(scope)), set())
        with self.assertRaises(EngineUnavailableError):
            asyncio.run(client.registered_entries_by_path_key(scope))

        async def write_config(payload: bytes) -> None:
            await asyncio.to_thread(
                storage.basic_memory_dir.mkdir, parents=True, exist_ok=True
            )
            await asyncio.to_thread(storage.config_file.write_bytes, payload)

        asyncio.run(write_config(b'{"projects": '))
        with self.assertRaises(EngineUnavailableError) as invalid:
            asyncio.run(client.registered_entries_by_path_key(scope))
        self.assertNotIn('{"projects": ', str(invalid.exception))
        self.assertNotIn(str(storage.config_file), str(invalid.exception))

        asyncio.run(write_config(b'{"projects": {"bad": {"path": "relative/notes"}}}'))
        with self.assertRaises(EngineUnavailableError):
            asyncio.run(client.registered_entries_by_path_key(scope))

        with self.assertRaises(EngineUnavailableError):
            asyncio.run(client.registered_path_keys(scope))

        # A valid, explicitly empty project map stays an empty collection.
        asyncio.run(write_config(b'{"projects": {}}'))
        self.assertEqual(asyncio.run(client.registered_path_keys(scope)), set())
        self.assertEqual(asyncio.run(client.registered_entries_by_path_key(scope)), {})

    def test_startup_directory_issue_distinguishes_missing_file_and_link(self) -> None:
        from memora.application.project_services import publication as publication_mod

        directory = self.root / "directory"
        directory.mkdir()
        plain_file = self.root / "plain.txt"
        plain_file.write_text("fixture", encoding="utf-8")
        self.assertIsNone(publication_mod._startup_directory_issue(directory))
        self.assertEqual(
            publication_mod._startup_directory_issue(plain_file), "not_directory"
        )
        self.assertEqual(
            publication_mod._startup_directory_issue(self.root / "absent"), "missing"
        )
        with patch.object(Path, "is_symlink", return_value=True):
            self.assertEqual(
                publication_mod._startup_directory_issue(directory), "symlink"
            )

    async def test_verify_registry_converts_readback_failure_to_domain_error(
        self,
    ) -> None:
        from memora.domain.engine import EngineUnavailableError

        db_engine = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(db_engine.dispose)
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(db_engine, expire_on_commit=False)
        owner, ws_id = str(uuid4()), str(uuid4())
        async with sessions() as session:
            session.add(User(id=owner, email="va@example.org", password_hash="x"))
            session.add(
                Workspace(
                    id=ws_id, owner_id=owner, data_dir=str(self.root / "users" / owner)
                )
            )
            await session.commit()
        ws = await StartupRegistryReadbackTests._workspace(sessions, ws_id)
        service = ProjectService(
            sessions,
            self.root,
            engine=FakeEngine(shared_mode_getter=lambda: False).as_knowledge_engine(),
        )
        storage = service.user_storage(ws)
        key = str(self.root / "notes")
        rows = [(1, "external-a", key)]

        with (
            patch.object(service, "_registry_rows", new=AsyncMock(return_value=rows)),
            patch.object(
                service,
                "_registered_entries",
                new=AsyncMock(
                    side_effect=EngineUnavailableError("Project registry read failed")
                ),
            ),
            self.assertRaises(ProjectRegistryUnavailable) as ctx,
        ):
            await service._synchronization.verify_registry(  # type: ignore[attr-defined]
                ws, storage, {key: "external-a"}, shared=False
            )
        self.assertIsInstance(ctx.exception.__cause__, EngineUnavailableError)

    async def test_synchronize_locked_refuses_start_when_readback_fails(self) -> None:
        from memora.domain.engine import EngineUnavailableError

        db_engine = create_async_engine(
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}"
        )
        self.addAsyncCleanup(db_engine.dispose)
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(db_engine, expire_on_commit=False)
        owner, ws_id = str(uuid4()), str(uuid4())
        async with sessions() as session:
            session.add(User(id=owner, email="vb@example.org", password_hash="x"))
            session.add(
                Workspace(
                    id=ws_id, owner_id=owner, data_dir=str(self.root / "users" / owner)
                )
            )
            await session.commit()
        ws = await StartupRegistryReadbackTests._workspace(sessions, ws_id)
        service = ProjectService(
            sessions,
            self.root,
            engine=FakeEngine(shared_mode_getter=lambda: False).as_knowledge_engine(),
        )
        await service.create(ws, "SyncRead")
        async with sessions() as session:
            await session.execute(
                update(Workspace)
                .where(Workspace.id == ws.id)
                .values(sync_pending=False)
            )
            await session.commit()

        ensure_runtime = AsyncMock(return_value={"running": False})
        with (
            patch.object(service, "_ensure_runtime", new=ensure_runtime),
            patch.object(
                service,
                "_registered_entries",
                new=AsyncMock(
                    side_effect=EngineUnavailableError("Project registry read failed")
                ),
            ),
        ):
            self.assertFalse(await service._synchronize_locked(ws))
            ensure_runtime.assert_not_awaited()
        self.assertTrue(
            (
                await StartupRegistryReadbackTests._workspace(sessions, ws_id)
            ).sync_pending
        )

        # A readable registry allows the next pass to proceed without a stale
        # error, while the runtime stub still prevents any real process spawn.
        with patch.object(
            service, "_ensure_runtime", new=AsyncMock(return_value={"running": False})
        ):
            self.assertFalse(await service._synchronize_locked(ws))


if __name__ == "__main__":
    unittest.main()
