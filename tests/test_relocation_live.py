"""Opt-in BM 1.1.0 test. Each mode gets a new platform and engine database."""

import asyncio
import hashlib
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4


@unittest.skipUnless(os.getenv("MEMORA_TEST_RUNTIME_ROOT"), "Requires disposable BM")
class LiveRenameTests(unittest.TestCase):
    def run_mode(self, mode: str, scenario: str = "online_move") -> None:
        runtime = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            # On macOS ``/var`` is a symlink to ``/private/var``; resolve the
            # temporary root so the subprocess and the platform storage agree.
            root = Path(tmp).resolve()
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_TEST_RUNTIME_ROOT=str(runtime),
                MEMORA_DATA_DIR=str(root),
                MEMORA_ENGINE_MODE=mode,
                MEMORA_SECRET_KEY=secrets.token_hex(32),
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            subprocess.run(
                [sys.executable, __file__, str(root), scenario],
                env=env,
                check=True,
                timeout=240,
            )

    def test_isolated_online_move(self):
        self.run_mode("isolated", "online_move")

    def test_shared_online_move(self):
        self.run_mode("shared", "online_move")

    def test_isolated_dual_reassociation(self):
        self.run_mode("isolated", "dual_reassociate")

    def test_shared_dual_reassociation(self):
        self.run_mode("shared", "dual_reassociate")

    def test_shared_dual_reassociation_background_first(self):
        self.run_mode("shared", "dual_reassociate_bg_first")

    def test_shared_blocked_project_does_not_block_others(self):
        # ADR-0014: an isolated `blocked` project must not stop other independent
        # projects from registering, indexing or being retrieved in the shared
        # engine, while its own access and upstream UUID stay protected.
        self.run_mode("shared", "blocked_isolation")


def check_online_move(root: Path) -> None:
    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.infrastructure.runtime.packages import runtime_python

    check = unittest.TestCase()
    check.assertEqual(DATA_ROOT, root.resolve())
    check.assertFalse(any(root.iterdir()))
    interpreter = runtime_python(Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]))
    check.assertTrue(interpreter.is_file())
    # Only select the test interpreter. Start, publication, PATCH and registry
    # verification all run through the platform's production code.
    manager.runtime_python = lambda _: interpreter
    asyncio.run(upgrade_database())
    base = "/api/workspace/projects"

    def mapping():
        with closing(sqlite3.connect(root / "platform.db")) as db:
            path, external = db.execute(
                "SELECT root_path, memory_project_id FROM project WHERE id=?",
                (UUID(pid).hex,),
            ).fetchone()
            return Path(path), external

    def assert_search():
        for _ in range(60):
            response = client.post(
                base + "/search",
                json={"project_ids": [pid], "q": "orchidreview", "mode": "indexed"},
            )
            check.assertEqual(response.status_code, 200, response.text)
            if "orchidreview" in response.text:
                check.assertEqual({row["project_id"] for row in response.json()}, {pid})
                return
            time.sleep(0.5)
        check.fail("BM did not return the synthetic note")

    with TestClient(app) as client:
        registration = client.post(
            "/api/register",
            json={"email": "move@example.org", "password": secrets.token_hex(16)},
        )
        client.headers["Authorization"] = (
            "Bearer " + registration.json()["access_token"]
        )
        project = client.post(
            base, json={"name": "Reports", "request_id": str(uuid4())}
        ).json()
        pid = project["id"]
        url = f"{base}/{pid}"
        body = "# orchidreview\n\nSynthetic content"
        write = client.post(
            url + "/notes", params={"path": "probe.md"}, json={"content": body}
        )
        check.assertEqual(write.status_code, 200, write.text)
        check.assertTrue(client.post(base + "/sync").json()["synced"])
        source, external = mapping()
        check.assertTrue(external)
        assert_search()
        # BM may add YAML metadata during initial indexing. Compare the
        # complete pre-move note (including that metadata) at both boundaries.
        original = client.get(url + "/notes/probe.md").json()["content"]
        check.assertIn(body, original)
        digest = hashlib.sha256((source / "probe.md").read_bytes()).digest()
        before = {
            p.pid for p in manager._api_processes.values() if p.returncode is None
        }
        check.assertTrue(before)
        payload = dict(
            name="Moved",
            move_directory=True,
            expected_version=0,
            request_id=str(uuid4()),
        )
        moved = client.patch(url + "/name", json=payload)
        check.assertEqual(moved.status_code, 200, moved.text)
        check.assertEqual(moved.json()["id"], pid)
        target, current = mapping()
        check.assertEqual(current, external)
        check.assertEqual(target, source.with_name("Moved"))
        check.assertFalse(source.exists())
        check.assertEqual(
            hashlib.sha256((target / "probe.md").read_bytes()).digest(), digest
        )
        after = {p.pid for p in manager._api_processes.values() if p.returncode is None}
        check.assertTrue(after and before.isdisjoint(after))
        check.assertEqual(
            client.get(url + "/notes/probe.md").json()["content"], original
        )
        check.assertEqual(
            client.patch(url + "/name", json=payload).json(), moved.json()
        )
        assert_search()

        # A registered but currently idle engine must not be left running.
        client.portal.call(manager.stop_workspace_apis)
        check.assertFalse(manager._api_processes)
        idle = client.patch(
            url + "/name",
            json=dict(
                name="Idle",
                move_directory=True,
                expected_version=1,
                request_id=str(uuid4()),
            ),
        )
        check.assertEqual(idle.status_code, 200, idle.text)
        check.assertEqual(mapping(), (source.with_name("Idle"), external))
        check.assertFalse(manager._api_processes)
        check.assertEqual(
            hashlib.sha256(
                (source.with_name("Idle") / "probe.md").read_bytes()
            ).digest(),
            digest,
        )
        assert_search()


def check_dual_reassociation(root: Path, *, background_first: bool = False) -> None:
    """Real BM regression for two bound projects externally renamed together."""
    import logging

    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.infrastructure.notes.views import read_project_registry
    from memora.infrastructure.project_storage import directory_manifest
    from memora.infrastructure.runtime.packages import runtime_python

    check = unittest.TestCase()
    check.assertEqual(DATA_ROOT, root.resolve())
    check.assertFalse(any(root.iterdir()))
    interpreter = runtime_python(Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]))
    check.assertTrue(interpreter.is_file())
    manager.runtime_python = lambda _: interpreter
    asyncio.run(upgrade_database())
    base = "/api/workspace/projects"
    captured: list[str] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.getMessage())

    handler = CaptureHandler()
    logging.getLogger("memora.application.projects").addHandler(handler)
    logging.getLogger("memora.application.search").addHandler(handler)
    logging.getLogger("memora.infrastructure.notes.views").addHandler(handler)

    def mapping(pid: str) -> tuple[Path, str | None]:
        with closing(sqlite3.connect(root / "platform.db")) as db:
            path, external = db.execute(
                "SELECT root_path, memory_project_id FROM project WHERE id=?",
                (UUID(pid).hex,),
            ).fetchone()
            return Path(path), external

    def wait_evidence(pid: str, directory: Path) -> None:
        for _ in range(90):
            with closing(sqlite3.connect(root / "platform.db")) as db:
                row = db.execute(
                    "SELECT manifest, pending_checkpoint_at, quarantined_at "
                    "FROM project_ownership_evidence WHERE project_id=?",
                    (UUID(pid).hex,),
                ).fetchone()
            disk = directory_manifest(directory)
            if row and row[0] == disk and row[1] is None and row[2] is None:
                return
            time.sleep(0.5)
        check.fail(f"ownership evidence did not settle for {pid}")

    def diag_snapshot(pids: list[str]) -> str:
        with closing(sqlite3.connect(root / "platform.db")) as db:
            sync_pending = db.execute("SELECT sync_pending FROM workspace").fetchall()
            tasks = db.execute(
                "SELECT project_id, stage, source_memory_project_id IS NOT NULL "
                "FROM project_rename_task"
            ).fetchall()
            bound = db.execute("SELECT id, memory_project_id FROM project").fetchall()
        running = sum(
            1 for p in manager._api_processes.values() if p.returncode is None
        )
        return (
            f"sync_pending={sync_pending} engine_running={running} "
            f"tasks={tasks} bound={[(i, bool(m)) for i, m in bound]} "
            f"pids={pids} logs={captured[-10:]}"
        )

    def assert_search(
        client: TestClient, pid: str, token: str, all_pids: list[str]
    ) -> None:
        for _ in range(60):
            response = client.post(
                base + "/search",
                json={"project_ids": [pid], "q": token, "mode": "indexed"},
            )
            if response.status_code != 200:
                check.fail(
                    f"search failed status={response.status_code} body={response.text} "
                    f"diag={diag_snapshot(all_pids)}"
                )
            if token in response.text:
                check.assertEqual({row["project_id"] for row in response.json()}, {pid})
                return
            time.sleep(0.5)
        check.fail(
            f"BM did not return token {token} for {pid}; diag={diag_snapshot(all_pids)}"
        )

    try:
        with TestClient(app) as client:
            registration = client.post(
                "/api/register",
                json={"email": "dual@example.org", "password": secrets.token_hex(16)},
            )
            check.assertEqual(registration.status_code, 200, registration.text)
            client.headers["Authorization"] = (
                "Bearer " + registration.json()["access_token"]
            )
            second = client.post(
                base, json={"name": "Second", "request_id": str(uuid4())}
            ).json()
            first = client.post(
                base, json={"name": "Reports", "request_id": str(uuid4())}
            ).json()
            pid1, pid2 = first["id"], second["id"]
            token1, token2 = "orchiddualalpha", "orchiddualbeta"
            for pid, token in ((pid1, token1), (pid2, token2)):
                write = client.post(
                    f"{base}/{pid}/notes",
                    params={"path": "probe.md"},
                    json={"content": f"# {token}\n\nSynthetic dual content"},
                )
                check.assertEqual(write.status_code, 200, write.text)
            check.assertTrue(client.post(base + "/sync").json()["synced"])
            assert_search(client, pid1, token1, [pid1, pid2])
            assert_search(client, pid2, token2, [pid1, pid2])
            source1, ext1 = mapping(pid1)
            source2, ext2 = mapping(pid2)
            check.assertTrue(ext1 and ext2 and ext1 != ext2)
            wait_evidence(pid1, source1)
            wait_evidence(pid2, source2)

            note1 = client.get(f"{base}/{pid1}/notes/probe.md").json()["content"]
            note2 = client.get(f"{base}/{pid2}/notes/probe.md").json()["content"]
            digest1 = hashlib.sha256((source1 / "probe.md").read_bytes()).digest()
            digest2 = hashlib.sha256((source2 / "probe.md").read_bytes()).digest()

            target1 = source1.with_name("Moved1")
            target2 = source2.with_name("Moved2")
            os.rename(source1, target1)
            os.rename(source2, target2)

            cand1 = client.get(f"{base}/{pid1}/reassociation-candidates")
            check.assertEqual(cand1.status_code, 200, cand1.text)
            cid1 = cand1.json()["candidates"][0]["candidate_id"]
            cand2 = client.get(f"{base}/{pid2}/reassociation-candidates")
            check.assertEqual(cand2.status_code, 200, cand2.text)
            cid2 = cand2.json()["candidates"][0]["candidate_id"]

            res1 = client.post(
                f"{base}/{pid1}/reassociate",
                json={
                    "candidate_id": cid1,
                    "expected_version": 0,
                    "request_id": str(uuid4()),
                },
            )
            check.assertEqual(res1.status_code, 503, res1.text)
            check.assertFalse(source1.exists())
            check.assertFalse(source2.exists())

            res2 = client.post(
                f"{base}/{pid2}/reassociate",
                json={
                    "candidate_id": cid2,
                    "expected_version": 0,
                    "request_id": str(uuid4()),
                },
            )
            check.assertEqual(res2.status_code, 200, res2.text)

            from memora.infrastructure.project_storage import (
                SharedEngineStorage,
                UserStorage,
            )
            from memora.infrastructure.runtime.layout import shared_engine

            storage = (
                SharedEngineStorage.for_root(root)
                if shared_engine()
                else next(
                    UserStorage.for_workspace(root, p.name, str(p))
                    for p in (root / "users").iterdir()
                    if p.is_dir()
                )
            )

            if background_first:
                # Simulate the background loop firing after project B finishes
                # while project A is still committed awaiting path update.
                check.assertFalse(manager.runtime_active(storage.engine_start_dir))
                client.portal.call(app.state.indexing._retry_registry_once)
                check.assertFalse(
                    manager.runtime_active(storage.engine_start_dir),
                    "shared engine must not start uncoordinatedly before recovery",
                )
                pre_rows = asyncio.run(read_project_registry(storage))
                check.assertIsNotNone(pre_rows)
                pre_by_ext = {
                    str(ext): Path(raw).resolve() for _, ext, raw in pre_rows or []
                }
                check.assertEqual(pre_by_ext.get(ext1), source1.resolve())
                check.assertEqual(pre_by_ext.get(ext2), target2.resolve())
                check.assertFalse(source1.exists())
                check.assertFalse(source2.exists())

            sync = client.post(base + "/sync")
            check.assertEqual(sync.status_code, 200, sync.text)
            check.assertTrue(sync.json()["synced"], diag_snapshot([pid1, pid2]))

            check.assertEqual(mapping(pid1), (target1, ext1))
            check.assertEqual(mapping(pid2), (target2, ext2))
            check.assertFalse(source1.exists())
            check.assertFalse(source2.exists())
            with closing(sqlite3.connect(root / "platform.db")) as db:
                tasks = db.execute(
                    "SELECT target_directory, stage FROM project_rename_task "
                    "ORDER BY target_directory"
                ).fetchall()
                sync_pending = db.execute(
                    "SELECT sync_pending FROM workspace"
                ).fetchall()
            check.assertEqual(tasks, [("Moved1", "completed"), ("Moved2", "completed")])
            check.assertEqual(sync_pending, [(0,)])
            check.assertEqual(
                hashlib.sha256((target1 / "probe.md").read_bytes()).digest(), digest1
            )
            check.assertEqual(
                hashlib.sha256((target2 / "probe.md").read_bytes()).digest(), digest2
            )
            check.assertEqual(
                client.get(f"{base}/{pid1}/notes/probe.md").json()["content"], note1
            )
            check.assertEqual(
                client.get(f"{base}/{pid2}/notes/probe.md").json()["content"], note2
            )

            # Confirm engine registry entries directly match both moved roots.
            rows = asyncio.run(read_project_registry(storage))
            check.assertIsNotNone(rows)
            by_ext = {str(ext): Path(raw).resolve() for _, ext, raw in rows or []}
            check.assertEqual(by_ext.get(ext1), target1.resolve())
            check.assertEqual(by_ext.get(ext2), target2.resolve())

            assert_search(client, pid1, token1, [pid1, pid2])
            assert_search(client, pid2, token2, [pid1, pid2])

            # After recovery completes, one background cycle and an engine restart
            # must preserve both original UUIDs and searchability.
            client.portal.call(app.state.indexing._retry_registry_once)
            client.portal.call(manager.stop_workspace_apis)
            check.assertFalse(manager._api_processes)
            assert_search(client, pid1, token1, [pid1, pid2])
            assert_search(client, pid2, token2, [pid1, pid2])
            after_rows = asyncio.run(read_project_registry(storage))
            check.assertIsNotNone(after_rows)
            after_by_ext = {
                str(ext): Path(raw).resolve() for _, ext, raw in after_rows or []
            }
            check.assertEqual(after_by_ext.get(ext1), target1.resolve())
            check.assertEqual(after_by_ext.get(ext2), target2.resolve())
            with closing(sqlite3.connect(root / "platform.db")) as db:
                check.assertEqual(
                    db.execute("SELECT sync_pending FROM workspace").fetchall(), [(0,)]
                )

            joined = "\n".join(captured)
            for forbidden in (source1, source2, target1, target2, root):
                check.assertNotIn(str(forbidden), joined)
    finally:
        logging.getLogger("memora.application.projects").removeHandler(handler)
        logging.getLogger("memora.application.search").removeHandler(handler)
        logging.getLogger("memora.infrastructure.notes.views").removeHandler(handler)


def check_blocked_isolation(root: Path) -> None:
    """Real BM regression: one blocked project must not stall its healthy peers.

    ADR-0014: an isolated ``blocked`` project (manual-intervention-only) must not
    stop other independent projects on the same shared engine from registering,
    indexing or being retrieved, while its own access and upstream UUID stay
    protected.
    """
    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.infrastructure.runtime.packages import runtime_python

    check = unittest.TestCase()
    check.assertEqual(DATA_ROOT, root.resolve())
    check.assertFalse(any(root.iterdir()))
    interpreter = runtime_python(Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]))
    check.assertTrue(interpreter.is_file())
    manager.runtime_python = lambda _: interpreter
    asyncio.run(upgrade_database())
    base = "/api/workspace/projects"

    def mapping(pid: str) -> tuple[str, str | None]:
        with closing(sqlite3.connect(root / "platform.db")) as db:
            path, external = db.execute(
                "SELECT root_path, memory_project_id FROM project WHERE id=?",
                (UUID(pid).hex,),
            ).fetchone()
            return path, external

    def project_row(pid: str) -> tuple[str, str, str, int]:
        with closing(sqlite3.connect(root / "platform.db")) as db:
            row = db.execute(
                "SELECT id, workspace_id, directory_name, revision "
                "FROM project WHERE id=?",
                (UUID(pid).hex,),
            ).fetchone()
        return row

    def assert_search(pid: str, token: str) -> None:
        for _ in range(60):
            response = client.post(
                base + "/search",
                json={"project_ids": [pid], "q": token, "mode": "indexed"},
            )
            check.assertEqual(response.status_code, 200, response.text)
            if token in response.text:
                check.assertEqual({row["project_id"] for row in response.json()}, {pid})
                return
            time.sleep(0.5)
        check.fail(f"BM did not return token {token} for {pid}")

    with TestClient(app) as client:
        registration = client.post(
            "/api/register",
            json={"email": "blocked@example.org", "password": secrets.token_hex(16)},
        )
        check.assertEqual(registration.status_code, 200, registration.text)
        client.headers["Authorization"] = (
            "Bearer " + registration.json()["access_token"]
        )
        blocked = client.post(
            base, json={"name": "BlockedA", "request_id": str(uuid4())}
        ).json()
        healthy = client.post(
            base, json={"name": "HealthyB", "request_id": str(uuid4())}
        ).json()
        pid_block, pid_healthy = blocked["id"], healthy["id"]
        for pid, token in (
            (pid_block, "orchidblocked"),
            (pid_healthy, "orchidhealthy"),
        ):
            write = client.post(
                f"{base}/{pid}/notes",
                params={"path": "probe.md"},
                json={"content": f"# {token}\n\nSynthetic content"},
            )
            check.assertEqual(write.status_code, 200, write.text)
        check.assertTrue(client.post(base + "/sync").json()["synced"])
        assert_search(pid_healthy, "orchidhealthy")
        _, ext_block = mapping(pid_block)
        check.assertTrue(ext_block)
        row_id, ws_id, directory_name, revision = project_row(pid_block)

        # Freeze this project as a durable `blocked` relocation (manual-only). Its
        # own directory stays registered so its upstream UUID is preserved, but a
        # blocked task can never auto-recover.
        with closing(sqlite3.connect(root / "platform.db", timeout=30)) as db:
            db.execute(
                "INSERT INTO project_rename_task ("
                "id, workspace_id, project_id, request_id, operation, "
                "source_name, target_name, source_directory, target_directory, "
                "source_memory_project_id, move_directory, expected_revision, "
                "applied_revision, stage, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                (
                    uuid4().hex,
                    ws_id,
                    row_id,
                    str(uuid4()),
                    "reassociate",
                    "BlockedA",
                    "BlockedA",
                    directory_name,
                    directory_name,
                    ext_block,
                    0,
                    revision,
                    revision,
                    "blocked",
                ),
            )
            db.commit()

        # The blocked project's own access stays isolated (409).
        denied = client.get(f"{base}/{pid_block}/notes/probe.md")
        check.assertEqual(denied.status_code, 409, denied.text)

        # A brand new project still registers while the peer is blocked.
        third = client.post(base, json={"name": "ThirdC", "request_id": str(uuid4())})
        check.assertEqual(third.status_code, 201, third.text)
        pid_third = third.json()["id"]
        write = client.post(
            f"{base}/{pid_third}/notes",
            params={"path": "probe.md"},
            json={"content": "# orchidthird\n\nSynthetic content"},
        )
        check.assertEqual(write.status_code, 200, write.text)

        # A plain sync must still succeed: the blocked peer must not stall it.
        sync = client.post(base + "/sync")
        check.assertEqual(sync.status_code, 200, sync.text)
        check.assertTrue(sync.json()["synced"], sync.text)

        # Basic Memory 1.1.0 does not index a project newly added to an
        # already-running engine through config/sync. Restart the shared engine
        # to verify that the blocked task survives, the new project is indexed,
        # and healthy projects remain retrievable.
        client.portal.call(manager.stop_workspace_apis)
        restarted = client.post(base + "/sync")
        check.assertEqual(restarted.status_code, 200, restarted.text)
        check.assertTrue(restarted.json()["synced"], restarted.text)

        # Registration and retrieval of healthy projects are restored.
        assert_search(pid_healthy, "orchidhealthy")
        assert_search(pid_third, "orchidthird")

        # The blocked project's upstream UUID binding is preserved untouched.
        check.assertEqual(mapping(pid_block)[1], ext_block)
        with closing(sqlite3.connect(root / "platform.db")) as db:
            stage = db.execute(
                "SELECT stage FROM project_rename_task WHERE project_id=?",
                (row_id,),
            ).fetchone()
        check.assertEqual(stage, ("blocked",))


if __name__ == "__main__":
    scenario = sys.argv[2] if len(sys.argv) > 2 else "online_move"
    if scenario == "dual_reassociate":
        check_dual_reassociation(Path(sys.argv[1]), background_first=False)
    elif scenario == "dual_reassociate_bg_first":
        check_dual_reassociation(Path(sys.argv[1]), background_first=True)
    elif scenario == "blocked_isolation":
        check_blocked_isolation(Path(sys.argv[1]))
    else:
        check_online_move(Path(sys.argv[1]))
