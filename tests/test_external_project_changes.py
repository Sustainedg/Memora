"""Exercise external folder changes across real application lifespans."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4


class ExternalProjectTests(unittest.TestCase):
    def test_engine_cannot_recreate_project_root(self):
        # Audit hooks are process-local and permanent, just as in the real engine.
        subprocess.run(
            [sys.executable, __file__, "guard"],
            check=True,
            timeout=30,
            env=dict(
                os.environ,
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            ),
        )

    def run_scenario(self, mode: str, *, live: bool = False) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_DATA_DIR=str(Path(tmp).resolve()),
                MEMORA_ENGINE_MODE=mode,
                MEMORA_SECRET_KEY=secrets.token_hex(32),
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            if live:
                env["MEMORA_TEST_RUNTIME_ROOT"] = os.environ["MEMORA_TEST_RUNTIME_ROOT"]
            # Restart the process as well as the ASGI lifespan. Reusing the
            # singleton services across TestClient loops leaks loop-bound locks.
            for phase in ("create", "restart"):
                subprocess.run(
                    [sys.executable, __file__, phase], env=env, check=True, timeout=180
                )

    def test_isolated_restart(self):
        self.run_scenario("isolated")

    def test_shared_restart(self):
        self.run_scenario("shared")

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_RUNTIME_ROOT"), "Requires disposable BM"
    )
    def test_live_restart(self):
        for mode in ("isolated", "shared"):
            with self.subTest(mode=mode):
                self.run_scenario(mode, live=True)


def exercise_guard() -> None:
    from memora.infrastructure.engines.basic_memory.runtime_server import (
        protect_project_roots,
    )

    with tempfile.TemporaryDirectory() as temp:
        users = Path(temp).resolve() / "users"
        root = users / "owner" / "project" / "example"
        root.mkdir(parents=True)
        protect_project_roots(users)
        root.mkdir(exist_ok=True)
        (root / "notes").mkdir()
        (root / "notes").rmdir()
        root.rmdir()
        with unittest.TestCase().assertRaises(PermissionError):
            root.mkdir(parents=True, exist_ok=True)
        (users / "owner" / "config" / "basic-memory").mkdir(parents=True)


def exercise(*, restart: bool) -> None:
    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.infrastructure.runtime.packages import runtime_python

    check = unittest.TestCase()
    runtime = os.getenv("MEMORA_TEST_RUNTIME_ROOT")
    if runtime:
        interpreter = runtime_python(Path(runtime))
        check.assertTrue(interpreter.is_file())
        manager.runtime_python = lambda _: interpreter
    if not restart:
        check.assertFalse(any(DATA_ROOT.iterdir()))
        asyncio.run(upgrade_database())
    base = "/api/workspace/projects"
    ids = DATA_ROOT / "test-project-ids.json"

    def authenticate(name):
        result = client.post(
            "/api/login" if restart else "/api/register",
            json={"email": f"{name}@example.org", "password": "temporary-test-account"},
        )
        return {"Authorization": "Bearer " + result.json()["access_token"]}

    def write(pid, headers, body):
        response = client.post(
            f"{base}/{pid}/notes?path=same.md", headers=headers, json={"content": body}
        )
        check.assertEqual(response.status_code, 200, response.text)

    def check_access():
        overview = client.get("/api/workspace/overview", headers=owner)
        check.assertEqual(overview.status_code, 200, overview.text)
        check.assertEqual(overview.json()["projects"], 1)
        check.assertEqual(overview.json()["notes"], 1)
        check.assertEqual(overview.json()["recent"][0]["project_id"], good)
        admin = client.get("/api/admin/overview", headers=owner)
        check.assertEqual(admin.status_code, 200, admin.text)
        check.assertEqual(admin.json()["notes"], 2)
        check.assertEqual(admin.json()["unavailable_projects"], 2)
        check.assertNotIn("same.md", admin.text)
        entries = {
            p["id"]: p["available"] for p in client.get(base, headers=owner).json()
        }
        check.assertEqual(entries, {good: True, deleted: False, moved: False})
        for pid in (deleted, moved):
            url = f"{base}/{pid}"
            check.assertEqual(
                client.put(url + "/default", headers=owner).status_code, 409
            )
            check.assertEqual(
                client.get(url + "/graph", headers=owner).status_code, 409
            )
            check.assertEqual(
                client.get(url + "/notes/same.md", headers=other).status_code, 404
            )
            check.assertEqual(
                client.post(
                    url + "/notes?path=same.md",
                    headers=owner,
                    json={"content": "wrong"},
                ).status_code,
                409,
            )
            result = client.post(
                base + "/search",
                headers=owner,
                json={"project_ids": [good, pid], "q": "sample", "mode": "indexed"},
            )
            check.assertEqual(result.status_code, 409)
        for pid, headers, value in (
            (good, owner, "sample owner"),
            (foreign, other, "sample other"),
        ):
            note = client.get(f"{base}/{pid}/notes/same.md", headers=headers)
            check.assertIn(value, note.json()["content"])
            graph = client.get(f"{base}/{pid}/graph", headers=headers).json()
            check.assertEqual([node["path"] for node in graph["nodes"]], ["same.md"])
        check.assertFalse(empty.exists())
        check.assertFalse(original.exists())

    with TestClient(app) as client:
        owner, other = authenticate("owner"), authenticate("other")
        root = (
            DATA_ROOT
            / client.get("/api/workspace/storage", headers=owner).json()["sync_root"]
        )
        empty, original = root / "空项目", root / "原名称"
        if not restart:
            good = client.get(base, headers=owner).json()[0]["id"]
            foreign = client.get(base, headers=other).json()[0]["id"]
            deleted, moved = [
                client.post(base, headers=owner, json={"name": name}).json()["id"]
                for name in ("空项目", "原名称")
            ]
            write(foreign, other, "sample other")
            if runtime:
                check.assertTrue(
                    client.post(base + "/sync", headers=owner).json()["synced"]
                )
            empty.rmdir()
            original.rename(root / "外部改名")
            write(good, owner, "sample owner")
            check_access()
            ids.write_text(json.dumps([good, foreign, deleted, moved]), encoding="utf8")
            return
        good, foreign, deleted, moved = json.loads(ids.read_text(encoding="utf8"))
        check_access()
        check.assertEqual(
            client.delete(f"{base}/{deleted}", headers=owner).status_code, 200
        )
        check.assertEqual(
            client.post(f"{base}/{deleted}/restore", headers=owner).status_code, 409
        )
        url = f"{base}/{moved}"
        candidates = client.get(
            url + "/reassociation-candidates", headers=owner
        ).json()["candidates"]
        check.assertEqual([item["name"] for item in candidates], ["外部改名"])
        result = client.post(
            url + "/reassociate",
            headers=owner,
            json={
                "candidate_id": candidates[0]["candidate_id"],
                "expected_version": 0,
                "request_id": str(uuid4()),
            },
        )
        check.assertEqual(result.status_code, 200, result.text)
        check.assertEqual(result.json()["id"], moved)
        check.assertTrue(
            all(p["available"] for p in client.get(base, headers=owner).json())
        )
        check.assertFalse(empty.exists())
        check.assertFalse(original.exists())
        if runtime:
            check.assertTrue(
                client.post(base + "/sync", headers=owner).json()["synced"]
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["guard"]:
        exercise_guard()
    elif sys.argv[1:] in (["create"], ["restart"]):
        exercise(restart=sys.argv[1] == "restart")
