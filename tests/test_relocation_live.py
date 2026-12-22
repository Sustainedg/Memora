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
    def run_mode(self, mode: str) -> None:
        runtime = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_TEST_RUNTIME_ROOT=str(runtime),
                MEMORA_DATA_DIR=tmp,
                MEMORA_ENGINE_MODE=mode,
                MEMORA_SECRET_KEY=secrets.token_hex(32),
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            subprocess.run(
                [sys.executable, __file__, tmp], env=env, check=True, timeout=240
            )

    def test_isolated_online_move(self):
        self.run_mode("isolated")

    def test_shared_online_move(self):
        self.run_mode("shared")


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


if __name__ == "__main__":
    check_online_move(Path(sys.argv[1]))
