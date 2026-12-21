"""Exercise deployment selection in clean interpreters with disposable databases."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4


class SharedEngineTests(unittest.TestCase):
    def run_scenario(self, live: bool) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_DATA_DIR=tmp,
                MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}",
                MEMORA_SECRET_KEY="temporary-test-signing-secret-123456",
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            if live:
                env["MEMORA_TEST_RUNTIME_ROOT"] = str(
                    Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
                )
                if os.getenv("MEMORA_TEST_SHARED_VECTORS"):
                    env["MEMORA_TEST_SHARED_VECTORS"] = "1"
            for mode, phase in [
                ("isolated", "seed"),
                ("shared", "verify"),
                ("isolated", "rollback"),
            ]:
                subprocess.run(
                    [sys.executable, __file__, phase],
                    env=env | {"MEMORA_ENGINE_MODE": mode},
                    check=True,
                    timeout=300,
                )

    def test_shared_permissions_and_rollback(self) -> None:
        self.run_scenario(False)

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_RUNTIME_ROOT"), "Requires installed Basic Memory"
    )
    def test_live_shared_search(self) -> None:
        self.run_scenario(True)


def scenario(phase: str) -> None:
    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.infrastructure.db.session import (
        DATA_ROOT,
        upgrade_database,
    )
    from memora.infrastructure.project_storage import SharedEngineStorage
    from memora.infrastructure.runtime.packages import runtime_python

    live = os.getenv("MEMORA_TEST_RUNTIME_ROOT")
    if live:
        # Only the interpreter comes from the installation. All mutable paths are temporary.
        python = runtime_python(Path(live))
        assert python.is_file()
        manager.runtime_python = lambda _: python
        app_runtime = Path(live)
    asyncio.run(upgrade_database())
    check = unittest.TestCase()
    base = "/api/workspace/projects"
    admin = "/api/admin/engine"
    with TestClient(app) as client:
        if live:
            from memora.application.embedding import EmbeddingService

            app.state.indexing.embedding = EmbeddingService(app_runtime)
        users = []
        for name in ("alphaonly", "betaonly"):
            action = "register" if phase == "seed" else "login"
            token = client.post(
                "/api/" + action,
                json={
                    "email": name + "@example.org",
                    "password": "temporary-long-password",
                },
            ).json()["access_token"]
            headers = {"Authorization": "Bearer " + token}
            pid = next(
                p["id"]
                for p in client.get(base, headers=headers).json()
                if p["is_default"]
            )
            users.append((headers, pid))
            path = f"{base}/{pid}/notes"
            if phase == "seed":
                check.assertEqual(
                    client.post(
                        path + "?path=same.md",
                        headers=headers,
                        json={"content": "# commonword\n\n" + name},
                    ).status_code,
                    200,
                )
                check.assertEqual(
                    client.put(
                        "/api/setup/config", headers=headers, json={"index_delay": 1234}
                    ).status_code,
                    200,
                )
            check.assertIn(
                name, client.get(path + "/same.md", headers=headers).json()["content"]
            )
            if phase == "rollback":
                check.assertEqual(
                    client.get("/api/setup/config", headers=headers).json()[
                        "index_delay"
                    ],
                    1234,
                )
        if phase != "verify":
            return
        (owner, a), (member, b) = users
        check.assertTrue(client.get("/api/me", headers=member).json()["shared_engine"])
        check.assertEqual(
            client.get("/api/setup/config", headers=member).status_code, 404
        )
        check.assertEqual(
            client.get(admin + "/setup/config", headers=member).status_code, 403
        )
        check.assertEqual(
            client.put(
                admin + "/setup/config", headers=member, json={"index_delay": 999}
            ).status_code,
            403,
        )
        check.assertEqual(
            client.put(
                admin + "/setup/config", headers=owner, json={"index_delay": 999}
            ).status_code,
            200,
        )
        check.assertEqual(
            client.get(admin + "/setup/config", headers=owner).json()["index_delay"],
            999,
        )
        check.assertEqual(
            client.put(
                admin + "/setup/config", headers=owner, json={"projects": {}}
            ).status_code,
            422,
        )
        for route in (
            admin + "/restart",
            admin + "/vector-job",
            "/api/workspace/runtime/restart",
            "/api/workspace/vector-job",
        ):
            check.assertEqual(
                client.post(route, headers=member, json={"full": True}).status_code, 403
            )
        check.assertEqual(
            client.get(admin + "/vector-job", headers=member).status_code, 403
        )
        for headers, own, other in ((owner, a, b), (member, b, a)):
            check.assertEqual(
                client.get(f"{base}/{own}/memory/search", headers=headers).status_code,
                403,
            )
            check.assertEqual(
                client.get(
                    "/api/memory/search?project_id=" + own, headers=headers
                ).status_code,
                403,
            )
            for suffix in ("notes/same.md", "graph", "memory/search"):
                check.assertEqual(
                    client.get(f"{base}/{other}/{suffix}", headers=headers).status_code,
                    404,
                )
            check.assertEqual(
                client.post(
                    base + "/search",
                    headers=headers,
                    json={"project_ids": [own, other], "q": "commonword"},
                ).status_code,
                404,
            )
        cfg = DATA_ROOT / "shared-engine/config/config.json"
        entries = json.loads(cfg.read_text("utf8"))["projects"]
        check.assertEqual(set(entries), {"main", "p_" + a, "p_" + b})
        for route, payload in [
            (
                admin + "/setup/settings",
                {
                    "values": {},
                    "embedding": {"provider": "openai", "api_key": "private-marker"},
                },
            ),
            (admin + "/setup/settings", {"values": {"private-marker": True}}),
        ]:
            denied = client.put(route, headers=owner, json=payload)
            check.assertEqual(denied.status_code, 422)
            check.assertNotIn("private-marker", denied.text)
        restart = client.post(admin + "/restart", headers=owner)
        check.assertEqual(restart.status_code, 202)
        check.assertEqual(restart.json()["operation"], "restart")
        if live:
            check.assertEqual(
                client.post(admin + "/restart", headers=owner).status_code, 409
            )
            check.assertEqual(
                client.post(
                    admin + "/vector-job", headers=owner, json={"full": True}
                ).status_code,
                409,
            )
        for _ in range(600):
            snapshot = client.get(admin + "/vector-job", headers=owner)
            check.assertEqual(snapshot.headers["cache-control"], "no-store")
            job = snapshot.json()["job"]
            check.assertEqual(job["id"], restart.json()["id"])
            if job["status"] != "running":
                break
            time.sleep(0.2)
        check.assertEqual(job["status"], "succeeded" if live else "failed", job)
        if not live:
            check.assertEqual(job["error"], "runtime_missing")
            fresh = client.post(
                "/api/register",
                json={
                    "email": "fresh@example.org",
                    "password": "temporary-long-password",
                },
            )
            fresh_headers = {"Authorization": "Bearer " + fresh.json()["access_token"]}
            fresh_id = client.get(base, headers=fresh_headers).json()[0]["id"]
            check.assertFalse(
                client.post(base + "/sync", headers=fresh_headers).json()["synced"]
            )
            created = client.post(base, headers=member, json={"name": "Temporary"})
            check.assertEqual(created.status_code, 201)
            pid = created.json()["id"]
            scope = f"{base}/{pid}"
            check.assertEqual(
                client.post(
                    scope + "/notes?path=same.md",
                    headers=member,
                    json={"content": "retained"},
                ).status_code,
                200,
            )
            check.assertEqual(client.delete(scope, headers=member).status_code, 200)
            check.assertNotIn("p_" + pid, json.loads(cfg.read_text("utf8"))["projects"])
            check.assertEqual(
                client.get(scope + "/notes/same.md", headers=member).status_code, 404
            )
            check.assertEqual(
                client.post(scope + "/restore", headers=member).status_code, 200
            )
            check.assertEqual(
                client.get(scope + "/notes/same.md", headers=member).json()["content"],
                "retained",
            )
            check.assertEqual(
                set(json.loads(cfg.read_text("utf8"))["projects"]),
                set(entries) | {"p_" + pid, "p_" + fresh_id},
            )
            check.assertFalse(
                client.post(base + "/sync", headers=member).json()["synced"]
            )
            check.assertEqual(
                client.post(
                    base + "/search",
                    headers=member,
                    json={"project_ids": [b], "q": "commonword"},
                ).status_code,
                409,
            )
            verify_agents(client, owner, member, DATA_ROOT)
            return
        for headers, _pid in users:
            check.assertTrue(
                client.post(base + "/sync", headers=headers).json()["synced"]
            )
            check.assertEqual(
                list(manager._api_processes),
                [SharedEngineStorage.for_root(DATA_ROOT).engine_start_dir],
            )
        for (headers, pid), name, other in zip(
            users, ("alphaonly", "betaonly"), ("betaonly", "alphaonly"), strict=True
        ):
            for _ in range(50):
                result = client.post(
                    base + "/search",
                    headers=headers,
                    json={"project_ids": [pid], "q": "commonword", "mode": "indexed"},
                )
                if result.status_code == 200 and result.json():
                    break
                time.sleep(0.5)
            check.assertEqual(result.status_code, 200)
            check.assertIn(name, result.text)
            check.assertNotIn(other, result.text)
            check.assertEqual(result.json()[0]["project_id"], pid)
            check.assertEqual(
                client.post(
                    base + "/search",
                    headers=headers,
                    json={"project_ids": [pid], "q": other, "mode": "indexed"},
                ).json(),
                [],
            )

        if os.getenv("MEMORA_TEST_SHARED_VECTORS"):
            route = admin + "/vector-job"
            submitted = client.post(route, headers=owner, json={"full": True})
            check.assertEqual(submitted.status_code, 202)
            check.assertEqual(
                client.post(route, headers=owner, json={"full": True}).status_code, 409
            )
            for _ in range(210):
                job = client.get(route, headers=owner).json()["job"]
                check.assertEqual(job["id"], submitted.json()["id"])
                if job["status"] != "running":
                    break
                time.sleep(1)
            check.assertEqual(job["status"], "succeeded", job)
            check.assertEqual(job["completed"], 2)
            for headers, pid in users:
                for mode in ("vector", "hybrid"):
                    result = client.post(
                        base + "/search",
                        headers=headers,
                        json={"project_ids": [pid], "q": "commonword", "mode": mode},
                    )
                    check.assertEqual(result.status_code, 200)
                    check.assertEqual(
                        {hit["project_id"] for hit in result.json()}, {pid}
                    )

        verify_agents(client, owner, member, DATA_ROOT)


def project_directory(root: Path, project_id: str) -> Path:
    """Read the persisted, independently stored directory for one Project."""
    import sqlite3
    from uuid import UUID

    with sqlite3.connect(root / "platform.db") as database:
        row = database.execute(
            "SELECT root_path FROM project WHERE id = ?", (UUID(project_id).hex,)
        ).fetchone()
    if row is None:
        raise AssertionError(f"Missing project row: {project_id}")
    return Path(row[0])


def verify_agents(
    client, owner: dict[str, str], member: dict[str, str], root: Path
) -> None:
    check = unittest.TestCase()
    agents = []
    base = "/api/agent/v1/projects"
    for headers, name in ((owner, "North"), (member, "South")):
        created = client.post(
            "/api/workspace/agents",
            headers=headers,
            json={"name": name, "request_id": str(uuid4())},
        )
        check.assertEqual(created.status_code, 201)
        agent = created.json()
        token = client.post(
            "/api/workspace/agents/" + agent["id"] + "/credentials", headers=headers
        ).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        pid = agent["project_id"]
        agents.append((auth, pid, name))
        check.assertEqual(
            client.post(
                f"{base}/{pid}/notes?path=same.md", headers=auth, json={"content": name}
            ).status_code,
            201,
        )
        directory = project_directory(root, pid)
        (directory / "test.pdf").write_bytes(name.encode())
    for (auth, pid, name), (_, foreign, other) in zip(
        agents, reversed(agents), strict=True
    ):
        for suffix in (
            "notes",
            "notes/same.md",
            "graph",
            "export?path=same.md",
            "attachments/test.pdf",
            "search?q=" + name,
        ):
            response = client.get(f"{base}/{pid}/{suffix}", headers=auth)
            check.assertEqual(response.status_code, 200, suffix)
            check.assertEqual(response.headers.get("cache-control"), "no-store", suffix)
            check.assertNotIn(other, response.text)
            if suffix.startswith(("attachments", "export")):
                check.assertIn(name, response.text)
            check.assertEqual(
                client.get(f"{base}/{foreign}/{suffix}", headers=auth).status_code, 404
            )
        for mode in ("indexed", "vector", "hybrid"):
            check.assertEqual(
                client.get(
                    f"{base}/{foreign}/search?q=test&mode={mode}", headers=auth
                ).status_code,
                404,
            )
        check.assertEqual(
            client.get("/api/admin/engine/vector-job", headers=auth).status_code, 401
        )


if __name__ == "__main__":
    scenario(sys.argv[1])
