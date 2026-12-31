"""Characterization, delegation, lock, and transaction tests for R5c ownership."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unicodedata
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import memora.application.project_services.ownership as ownership_mod
from memora.application.project_services.ownership import (
    ProjectOwnershipService,
    index_checkpoint_matches,
    manifest_files,
)
from memora.application.projects import (
    ProjectQuarantined,
    ProjectService,
    ProjectStorageMissing,
)
from memora.infrastructure.db.models import (
    Base,
    Project,
    ProjectOwnershipEvidence,
    User,
    Workspace,
)
from memora.infrastructure.engines.fake import FakeEngine
from memora.infrastructure.notes.filesystem import markdown_files
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _idle_status_for(manifest: str) -> dict[str, object]:
    files = json.loads(manifest)["files"]
    observed = {
        row["path"]: {"checksum": row["sha256"], "size": row["size"]} for row in files
    }
    count = len(observed)
    return {
        "total_files": count,
        "files_on_disk": count,
        "phase": "idle",
        "last_indexed_at": "2026-12-31T00:00:00+00:00",
        "stages": {
            name: {"phase": "idle", "pending": 0}
            for name in ("files", "relations", "embeddings")
        },
        "observed_files": observed,
    }


class PureOwnershipPredicateTests(unittest.TestCase):
    def test_manifest_files_equivalence_and_validation(self) -> None:
        nfc = unicodedata.normalize("NFC", "周报/カフェ.md")
        nfd = unicodedata.normalize("NFD", "周报/カフェ.md")
        valid_manifest = json.dumps(
            {
                "version": 2,
                "root": {"dev": 1, "ino": 2},
                "directories": ["周报"],
                "files": [
                    {"path": nfd, "sha256": "ABCDEF" * 10 + "0123", "size": 42},
                    {"path": "empty.md", "sha256": "0" * 64, "size": 0},
                ],
            },
            ensure_ascii=False,
        )
        expected = {
            nfc: (("ABCDEF" * 10 + "0123").lower(), 42),
            "empty.md": ("0" * 64, 0),
        }
        self.assertEqual(manifest_files(valid_manifest), expected)
        self.assertEqual(ProjectService._manifest_files(valid_manifest), expected)

        invalid_cases = [
            "",
            "not-json",
            "[]",
            json.dumps({"files": "not-a-list"}),
            json.dumps({"files": ["not-a-dict"]}),
            json.dumps({"files": [{"path": 1, "sha256": "a" * 64, "size": 0}]}),
            json.dumps({"files": [{"path": "a.md", "sha256": 123, "size": 0}]}),
            json.dumps({"files": [{"path": "a.md", "sha256": "a" * 64, "size": True}]}),
            json.dumps(
                {
                    "files": [
                        {"path": nfc, "sha256": "a" * 64, "size": 1},
                        {"path": nfd, "sha256": "a" * 64, "size": 1},
                    ]
                }
            ),
        ]
        for raw in invalid_cases:
            with self.subTest(raw=raw):
                self.assertIsNone(manifest_files(raw))
                self.assertIsNone(ProjectService._manifest_files(raw))

    def test_index_checkpoint_matches_equivalence_and_rejections(self) -> None:
        nfd = unicodedata.normalize("NFD", "笔记/café.md")
        nfc = unicodedata.normalize("NFC", "笔记/café.md")
        digest = "AA" * 32
        manifest = json.dumps(
            {"files": [{"path": nfd, "sha256": digest, "size": 128}]},
            ensure_ascii=False,
        )
        matching_status: dict[str, object] = {
            "phase": "idle",
            "last_indexed_at": "2026-12-31T00:00:00Z",
            "total_files": 1,
            "files_on_disk": 1,
            "stages": {
                "files": {"phase": "idle", "pending": 0},
                "relations": {"phase": "idle", "pending": 0},
                "embeddings": {"phase": "idle", "pending": 0},
            },
            "observed_files": {
                nfc: {"checksum": digest.lower(), "size": 128},
            },
        }
        self.assertTrue(index_checkpoint_matches(matching_status, manifest))
        self.assertTrue(
            ProjectService._index_checkpoint_matches(matching_status, manifest)
        )

        rejections: list[tuple[str, dict[str, object], str]] = [
            ("invalid_manifest", matching_status, "{"),
            (
                "bool_total_files",
                {**matching_status, "total_files": True, "files_on_disk": 1},
                manifest,
            ),
            (
                "bool_files_on_disk",
                {**matching_status, "files_on_disk": True},
                manifest,
            ),
            (
                "missing_stage",
                {
                    **matching_status,
                    "stages": {
                        "files": {"phase": "idle", "pending": 0},
                        "relations": {"phase": "idle", "pending": 0},
                    },
                },
                manifest,
            ),
            (
                "bool_proof_size",
                {
                    **matching_status,
                    "observed_files": {nfc: {"checksum": digest.lower(), "size": True}},
                },
                manifest,
            ),
        ]
        for label, status, raw_manifest in rejections:
            with self.subTest(label=label):
                self.assertFalse(index_checkpoint_matches(status, raw_manifest))
                self.assertFalse(
                    ProjectService._index_checkpoint_matches(status, raw_manifest)
                )


class OwnershipDelegationAndSemanticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="memora-r5c-")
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
        self.owner_id = str(uuid4())
        self.workspace_id = str(uuid4())
        self.home = self.root / "users" / self.owner_id
        async with self.sessions() as session:
            session.add(
                User(
                    id=self.owner_id,
                    email="r5c@example.org",
                    password_hash="not-used",
                )
            )
            session.add(
                Workspace(
                    id=self.workspace_id,
                    owner_id=self.owner_id,
                    data_dir=str(self.home),
                )
            )
            await session.commit()
        self.fake = FakeEngine(shared_mode_getter=lambda: False).as_knowledge_engine()
        self.service = ProjectService(self.sessions, self.root, engine=self.fake)
        patcher = patch("memora.application.projects.shared_engine", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _workspace(self) -> Workspace:
        async with self.sessions() as session:
            ws = await session.get(Workspace, self.workspace_id)
            assert ws is not None
            return ws

    async def _evidence(self, project_id: str) -> ProjectOwnershipEvidence:
        async with self.sessions() as session:
            row = await session.get(
                ProjectOwnershipEvidence, (self.workspace_id, project_id)
            )
            assert row is not None
            return row

    async def test_shared_state_and_scan_counts_offline_and_online(self) -> None:
        self.assertIsInstance(self.service._ownership, ProjectOwnershipService)
        self.assertIs(self.service._ownership._sessions, self.sessions)

        ws = await self._workspace()
        project = await self.service.create(ws, "R5c项目")
        root = Path(project.root_path)

        scans: list[Path] = []
        real_manifest = ownership_mod.directory_manifest

        def count_scan(path: Path) -> str:
            scans.append(path)
            return real_manifest(path)

        with patch.object(ownership_mod, "directory_manifest", side_effect=count_scan):
            await markdown_files.create(root, "周报/第一篇.md", "离线内容")
            # Ordinary reads and root checks never scan manifests or refresh evidence.
            await self.service.project_root(ws, project)
            await markdown_files.read(root, "周报/第一篇.md")
            self.assertEqual(len(scans), 0)

            # Offline refresh with changed content scans once and adopts immediately.
            self.assertTrue(
                await self.service.refresh_ownership_evidence(ws.id, project.id)
            )
            self.assertEqual(len(scans), 1)
            adopted_offline = (await self._evidence(project.id)).manifest

            # Unchanged refresh scans once and skips online checkpoint verification.
            scans.clear()
            self.assertTrue(
                await self.service.refresh_ownership_evidence(ws.id, project.id)
            )
            self.assertEqual(len(scans), 1)

            # Online idle checkpoint refresh scans twice (initial + post-status rescan).
            external = str(uuid4())
            async with self.sessions() as session:
                await session.execute(
                    update(Project)
                    .where(Project.id == project.id)
                    .values(memory_project_id=external)
                )
                await session.commit()
            await asyncio.to_thread(
                (root / "周报" / "第一篇.md").write_text,
                "在线更新内容",
                "utf-8",
            )
            expected_online_manifest = await asyncio.to_thread(real_manifest, root)
            self.assertNotEqual(adopted_offline, expected_online_manifest)

            scans.clear()
            with (
                patch.object(
                    self.service, "_running_url", return_value="http://127.0.0.1:9"
                ),
                patch.object(
                    self.service,
                    "_registry_rows",
                    return_value=[(1, external, str(root))],
                ),
                patch.object(
                    self.service,
                    "_index_status",
                    return_value=_idle_status_for(expected_online_manifest),
                ),
            ):
                self.assertTrue(
                    await self.service.refresh_ownership_evidence(ws.id, project.id)
                )
            self.assertEqual(len(scans), 2)
            self.assertEqual(
                (await self._evidence(project.id)).manifest, expected_online_manifest
            )

    async def test_offline_refresh_never_adopts_once_checkpoint_is_pending(
        self,
    ) -> None:
        ws = await self._workspace()
        project = await self.service.create(ws, "待验保护")
        root = Path(project.root_path)
        await asyncio.to_thread((root / "note.md").write_text, "初始", "utf-8")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(ws.id, project.id)
        )
        trusted_manifest = (await self._evidence(project.id)).manifest

        await asyncio.to_thread((root / "note.md").write_text, "待验改动", "utf-8")
        async with self.sessions() as session:
            row = await session.get(ProjectOwnershipEvidence, (ws.id, project.id))
            assert row is not None
            row.pending_checkpoint_at = datetime.now(UTC)
            await session.commit()

        # Both refresh_ownership_evidence and finalize_ownership_checkpoint must
        # refuse adoption while the engine is offline.
        self.assertFalse(
            await self.service.refresh_ownership_evidence(ws.id, project.id)
        )
        self.assertFalse(
            await self.service.finalize_ownership_checkpoint(ws.id, project.id)
        )
        after = await self._evidence(project.id)
        self.assertEqual(after.manifest, trusted_manifest)
        self.assertIsNotNone(after.pending_checkpoint_at)

    async def test_revision_drift_during_scan_aborts_evidence_adoption(self) -> None:
        ws = await self._workspace()
        project = await self.service.create(ws, "修订竞争")
        root = Path(project.root_path)
        await asyncio.to_thread((root / "race.md").write_text, "修改前", "utf-8")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(ws.id, project.id)
        )
        before_manifest = (await self._evidence(project.id)).manifest
        await asyncio.to_thread((root / "race.md").write_text, "修改后", "utf-8")

        # Window 1: concurrent rename bumps revision between initial load and post-scan check.
        real_project_root = self.service.project_root
        bumped_first = False

        async def root_then_bump(target_ws: Workspace, target_proj: Project) -> Path:
            nonlocal bumped_first
            resolved = await real_project_root(target_ws, target_proj)
            if not bumped_first:
                bumped_first = True
                async with self.sessions() as session:
                    await session.execute(
                        update(Project)
                        .where(Project.id == project.id)
                        .values(revision=Project.revision + 1)
                    )
                    await session.commit()
            return resolved

        with patch.object(self.service, "project_root", side_effect=root_then_bump):
            self.assertFalse(
                await self.service.refresh_ownership_evidence(ws.id, project.id)
            )
        self.assertTrue(bumped_first)
        self.assertEqual((await self._evidence(project.id)).manifest, before_manifest)

        # Window 2: concurrent rename bumps revision during online index checkpoint wait.
        external = str(uuid4())
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            await session.commit()
        expected_manifest = await asyncio.to_thread(
            ownership_mod.directory_manifest, root
        )
        bumped_second = False

        async def status_then_bump(_ws: Workspace, _ext: str) -> dict[str, object]:
            nonlocal bumped_second
            bumped_second = True
            async with self.sessions() as session:
                await session.execute(
                    update(Project)
                    .where(Project.id == project.id)
                    .values(revision=Project.revision + 1)
                )
                await session.commit()
            return _idle_status_for(expected_manifest)

        with (
            patch.object(
                self.service, "_running_url", return_value="http://127.0.0.1:9"
            ),
            patch.object(
                self.service,
                "_registry_rows",
                return_value=[(1, external, str(root))],
            ),
            patch.object(self.service, "_index_status", side_effect=status_then_bump),
        ):
            self.assertFalse(
                await self.service.refresh_ownership_evidence(ws.id, project.id)
            )
        self.assertTrue(bumped_second)
        self.assertEqual((await self._evidence(project.id)).manifest, before_manifest)

    async def test_finalize_checkpoint_shares_locks_order_and_releases_on_cancel(
        self,
    ) -> None:
        ws = await self._workspace()
        project = await self.service.create(ws, "锁与取消")
        root = Path(project.root_path)
        await asyncio.to_thread((root / "lock.md").write_text, "v1", "utf-8")
        self.assertTrue(
            await self.service.refresh_ownership_evidence(ws.id, project.id)
        )
        old_manifest = (await self._evidence(project.id)).manifest

        external = str(uuid4())
        await asyncio.to_thread((root / "lock.md").write_text, "v2", "utf-8")
        async with self.sessions() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(memory_project_id=external)
            )
            row = await session.get(ProjectOwnershipEvidence, (ws.id, project.id))
            assert row is not None
            row.pending_checkpoint_at = datetime.now(UTC)
            await session.commit()

        # Record lock state on entry, before the project gate can acquire.
        from contextlib import asynccontextmanager

        original_gate = self.service.project_gate
        workspace_held_on_entry: list[bool] = []

        @asynccontextmanager
        async def observed_gate(project_id: str):
            workspace_held_on_entry.append(self.service.workspace_lock(ws.id).locked())
            async with original_gate(project_id):
                yield

        entered_status = asyncio.Event()
        block_forever = asyncio.Event()
        observed_locks: dict[str, bool] = {}

        async def slow_status(_ws: Workspace, _ext: str) -> dict[str, object]:
            ws_lock = self.service.workspace_lock(ws.id)
            proj_lock = self.service._project_locks[project.id]
            observed_locks["ws_same_dict"] = ws_lock is self.service._locks[ws.id]
            observed_locks["ws_locked"] = ws_lock.locked()
            observed_locks["proj_locked"] = proj_lock.locked()
            entered_status.set()
            await block_forever.wait()
            return {}

        with (
            patch.object(
                self.service, "_running_url", return_value="http://127.0.0.1:9"
            ),
            patch.object(
                self.service,
                "_registry_rows",
                return_value=[(1, external, str(root))],
            ),
            patch.object(self.service, "project_gate", observed_gate),
            patch.object(self.service, "_index_status", side_effect=slow_status),
        ):
            task = asyncio.create_task(
                self.service.finalize_ownership_checkpoint(ws.id, project.id)
            )
            await asyncio.wait_for(entered_status.wait(), timeout=5.0)
            self.assertEqual(
                observed_locks,
                {"ws_same_dict": True, "ws_locked": True, "proj_locked": True},
            )
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(workspace_held_on_entry, [True])
        # Both locks on the single ProjectService must be released after cancellation,
        # and evidence must remain uncommitted at old_manifest.
        self.assertFalse(self.service.workspace_lock(ws.id).locked())
        self.assertFalse(self.service._project_locks[project.id].locked())
        after = await self._evidence(project.id)
        self.assertEqual(after.manifest, old_manifest)
        self.assertIsNotNone(after.pending_checkpoint_at)

    async def test_missing_directory_is_never_recreated_and_exception_identities_hold(
        self,
    ) -> None:
        ws = await self._workspace()
        project = await self.service.create(ws, "消失目录")
        root = Path(project.root_path)
        await asyncio.to_thread(root.rmdir)
        self.assertFalse(await asyncio.to_thread(root.exists))

        with self.assertRaises(ProjectStorageMissing) as missing_ctx:
            await self.service.project_root(ws, project)
        self.assertIs(type(missing_ctx.exception), ProjectStorageMissing)
        self.assertFalse(await asyncio.to_thread(root.exists))

        self.assertFalse(
            await self.service.refresh_ownership_evidence(ws.id, project.id)
        )
        self.assertFalse(await asyncio.to_thread(root.exists))

        # Recreate an impostor directory and mock root identity mismatch to confirm
        # exact ProjectQuarantined exception identity from projects.py.
        await asyncio.to_thread(root.mkdir)
        with patch.object(
            ownership_mod, "directory_root_identity", return_value=(777777, 777777)
        ) as mocked_identity:
            with self.assertRaises(ProjectQuarantined) as quarantine_ctx:
                await self.service.project_root(ws, project)
            self.assertIs(type(quarantine_ctx.exception), ProjectQuarantined)
            self.assertEqual(mocked_identity.call_count, 1)


if __name__ == "__main__":
    unittest.main()
