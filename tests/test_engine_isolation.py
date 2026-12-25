"""End-to-end API isolation using the in-memory FakeEngine assembly."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class FakeEngineIsolationTests(unittest.TestCase):
    def test_dual_user_agent_proxy_and_maintenance_contract(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_DATA_DIR=tmp,
                MEMORA_DATABASE_URL=(
                    f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}"
                ),
                MEMORA_SECRET_KEY="{{SECRET_iso12345}}",
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
                PYTHONUTF8="1",
            )
            result = subprocess.run(
                [sys.executable, __file__, str(root)],
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("isolation-ok", result.stdout)


def _workspace_id(root: Path, email: str) -> str:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(root / "platform.db")) as database:
        row = database.execute(
            "SELECT w.id FROM workspace w JOIN user_account u ON u.id=w.owner_id"
            " WHERE u.email = ?",
            (email,),
        ).fetchone()
    assert row is not None
    value = row[0]
    # SQLAlchemy stores UUIDs as 32-character hex on SQLite.
    text = str(value)
    if len(text) == 32:
        return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"
    return text


def scenario(root_text: str) -> None:
    import asyncio
    from dataclasses import replace
    from types import SimpleNamespace
    from uuid import uuid4

    from memora.domain.engine import ProxyResponse
    from memora.infrastructure.engines.factory import bind_engine
    from memora.infrastructure.engines.fake import FakeEngine

    root = Path(root_text).resolve()
    fake = FakeEngine(engine_id="basic_memory", display_name="Basic Memory")
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database

    bind_engine(fake, DATA_ROOT)
    asyncio.run(upgrade_database())

    from fastapi.testclient import TestClient
    from memora.app import app

    fake.runtime.set_pre_start_hook(None)

    ensure_count = 0
    original_ensure = fake.runtime.ensure_ready

    async def counted_ensure(scope):
        nonlocal ensure_count
        ensure_count += 1
        return await original_ensure(scope)

    fake.runtime.ensure_ready = counted_ensure  # type: ignore[method-assign]

    with TestClient(app) as client:
        users = {}
        for name in ("alpha", "beta"):
            response = client.post(
                "/api/register",
                json={
                    "email": f"{name}@example.org",
                    "password": "{{SECRET_iso12345}}",
                },
            )
            assert response.status_code == 200, response.text
            users[name] = {"Authorization": "Bearer " + response.json()["access_token"]}
        admin = users["alpha"]
        other = users["beta"]

        # Dual-user multi-project CRUD and cross-user denial.
        projects = {}
        for key, name in (("a1", "AlphaOne"), ("a2", "AlphaTwo")):
            created = client.post(
                "/api/workspace/projects",
                headers=admin,
                json={"name": name, "request_id": str(uuid4())},
            )
            assert created.status_code == 201, created.text
            projects[key] = created.json()["id"]
        beta_project = client.post(
            "/api/workspace/projects",
            headers=other,
            json={"name": "BetaOne", "request_id": str(uuid4())},
        )
        assert beta_project.status_code == 201, beta_project.text
        projects["b1"] = beta_project.json()["id"]
        for headers in (admin, other):
            synced = client.post("/api/workspace/projects/sync", headers=headers)
            assert synced.status_code == 200, synced.text
            assert synced.json()["synced"] is True, synced.text
        for pid, name in (
            (projects["a1"], "note-a1.md"),
            (projects["a2"], "note-a2.md"),
        ):
            saved = client.post(
                f"/api/workspace/projects/{pid}/notes",
                params={"path": name},
                headers=admin,
                json={"content": f"# {name}\n\nsecret-alpha"},
            )
            assert saved.status_code == 200, saved.text
        blocked = client.get(
            f"/api/workspace/projects/{projects['a1']}/notes/note-a1.md",
            headers=other,
        )
        assert blocked.status_code == 404, blocked.text
        assert (
            client.get(
                f"/api/workspace/projects/{projects['b1']}/graph",
                headers=admin,
            ).status_code
            == 404
        )

        workspace = _workspace_id(root, "alpha@example.org")
        scope = SimpleNamespace(
            id=workspace,
            owner_id=None,
            data_dir=None,
        )
        # Seed FakeEngine search hits for this workspace scope.
        from memora.domain.engine import EngineScope

        alpha_scope = EngineScope(
            scope_id=workspace,
            mode="isolated",
            owner_id=None,
            workspace_data_dir=None,
        )
        del scope
        from memora.domain.engine import EngineSearchHit

        fake.search.seed_hits(
            alpha_scope,
            [EngineSearchHit(project_id=projects["a1"], file_path="note-a1.md")],
        )
        single = client.post(
            "/api/workspace/projects/search",
            headers=admin,
            json={"project_ids": [projects["a1"]], "q": "secret", "mode": "indexed"},
        )
        assert single.status_code == 200, single.text
        assert [row["project_id"] for row in single.json()] == [projects["a1"]]
        fake.search.seed_hits(
            alpha_scope,
            [
                EngineSearchHit(project_id=projects["a1"], file_path="note-a1.md"),
                EngineSearchHit(project_id=projects["a2"], file_path="note-a2.md"),
            ],
        )
        multi = client.post(
            "/api/workspace/projects/search",
            headers=admin,
            json={
                "project_ids": [projects["a1"], projects["a2"]],
                "q": "secret",
                "mode": "hybrid",
            },
        )
        assert multi.status_code == 200, multi.text
        assert {row["project_id"] for row in multi.json()} == {
            projects["a1"],
            projects["a2"],
        }
        cross = client.post(
            "/api/workspace/projects/search",
            headers=admin,
            json={
                "project_ids": [projects["a1"], projects["b1"]],
                "q": "secret",
                "mode": "indexed",
            },
        )
        assert cross.status_code == 404, cross.text
        fake.search.seed_hits(
            alpha_scope,
            [
                EngineSearchHit(project_id=projects["a1"], file_path="note-a1.md"),
                EngineSearchHit(project_id=projects["b1"], file_path="leak.md"),
            ],
        )
        leaked = client.post(
            "/api/workspace/projects/search",
            headers=admin,
            json={"project_ids": [projects["a1"]], "q": "secret", "mode": "indexed"},
        )
        assert leaked.status_code == 409, leaked.text
        assert "secret-alpha" not in leaked.text
        fake.search.seed_hits(alpha_scope, [])

        # Vector statistics stay unknown instead of faking zero.
        vector_job = client.get(
            f"/api/workspace/vector-job?project_id={projects['a1']}",
            headers=admin,
        )
        assert vector_job.status_code == 200, vector_job.text
        assert vector_job.json()["vectors"] == {
            "total": None,
            "ready": None,
            "pending": None,
            "available": False,
        }

        # Human proxy forwards through EngineProxyPort and obeys capability switch.
        fake.proxy_response = ProxyResponse(
            status_code=200,
            content=b"proxied",
            media_type="application/json",
            headers={"accept-query": "GET"},
        )
        proxied = client.get(
            f"/api/workspace/projects/{projects['a1']}/memory/search",
            headers=admin,
        )
        assert proxied.status_code == 200, proxied.text
        assert proxied.content == b"proxied"
        assert proxied.headers.get("accept-query") == "GET"
        proxy = fake.proxy
        fake.proxy = None
        assert (
            client.get(
                f"/api/workspace/projects/{projects['a1']}/memory/search",
                headers=admin,
            ).status_code
            == 404
        )
        fake.proxy = proxy
        fake.capabilities = replace(fake.capabilities, supports_http_proxy=False)
        assert (
            client.get(
                f"/api/workspace/projects/{projects['a1']}/memory/search",
                headers=admin,
            ).status_code
            == 403
        )
        fake.capabilities = replace(fake.capabilities, supports_http_proxy=True)

        # Agent private project and shared project grant matrix.
        created_agent = client.post(
            "/api/workspace/agents",
            headers=admin,
            json={"name": "Worker", "request_id": str(uuid4())},
        )
        assert created_agent.status_code == 201, created_agent.text
        agent_id = created_agent.json()["id"]
        agent_project = created_agent.json()["project_id"]
        credential = client.post(
            f"/api/workspace/agents/{agent_id}/credentials", headers=admin
        )
        assert credential.status_code == 201, credential.text
        agent_headers = {"Authorization": "Bearer " + credential.json()["token"]}
        discovered = client.get("/api/agent/v1/projects", headers=agent_headers)
        assert discovered.status_code == 200, discovered.text
        assert [item["id"] for item in discovered.json()] == [agent_project]
        assert (
            client.get(
                f"/api/agent/v1/projects/{projects['a1']}/notes/note-a1.md",
                headers=agent_headers,
            ).status_code
            == 404
        )
        agent_note = client.post(
            f"/api/agent/v1/projects/{agent_project}/notes",
            params={"path": "agent.md"},
            headers=agent_headers,
            json={"content": "agent private"},
        )
        assert agent_note.status_code == 201, agent_note.text
        shared = client.post(
            "/api/workspace/projects",
            headers=admin,
            json={"name": "SharedTeam", "shared": True, "request_id": str(uuid4())},
        )
        assert shared.status_code == 201, shared.text
        shared_id = shared.json()["id"]
        granted = client.put(
            f"/api/workspace/projects/{shared_id}/members/{agent_id}",
            headers=admin,
            json={"access": "read", "version": 0},
        )
        assert granted.status_code == 204, granted.text
        assert (
            client.post(
                f"/api/agent/v1/projects/{shared_id}/notes",
                params={"path": "shared.md"},
                headers=agent_headers,
                json={"content": "denied"},
            ).status_code
            == 404
        )
        granted = client.put(
            f"/api/workspace/projects/{shared_id}/members/{agent_id}",
            headers=admin,
            json={"access": "write", "version": 1},
        )
        assert granted.status_code == 204, granted.text
        assert (
            client.post(
                f"/api/agent/v1/projects/{shared_id}/notes",
                params={"path": "shared.md"},
                headers=agent_headers,
                json={"content": "allowed"},
            ).status_code
            == 201
        )

        # Read-only admin capability summary never triggers an engine start.
        before_status = ensure_count
        status = client.get("/api/admin/engine/status", headers=admin)
        assert status.status_code == 200, status.text
        assert status.headers.get("cache-control") == "no-store"
        body = status.json()
        for key in (
            "installed_version",
            "selection_error",
            "environment",
            "maintenance",
            "context",
            "candidate_hint",
            "job_id",
            "engine",
        ):
            assert key in body, key
        assert body["engine"]["id"] == "basic_memory"
        assert body["engine"]["display_name"] == "Basic Memory"
        assert "modes" in body["engine"]["capabilities"]
        assert ensure_count == before_status

        # Switch maintenance blocks every business write surface with 409.
        fake.runtime.enter_switch_maintenance()
        try:
            assert (
                client.post(
                    f"/api/workspace/projects/{projects['a1']}/notes",
                    params={"path": "blocked.md"},
                    headers=admin,
                    json={"content": "blocked"},
                ).status_code
                == 409
            )
            assert (
                client.put(
                    "/api/setup/config",
                    headers=admin,
                    json={"default_search_type": "hybrid"},
                ).status_code
                == 409
            )
            assert (
                client.post(
                    "/api/workspace/agents",
                    headers=admin,
                    json={"name": "Blocked", "request_id": str(uuid4())},
                ).status_code
                == 409
            )
            assert (
                client.post(
                    "/api/register",
                    json={
                        "email": f"blocked-{uuid4()}@example.org",
                        "password": "{{SECRET_iso12345}}",
                    },
                ).status_code
                == 409
            )
        finally:
            fake.runtime.leave_switch_maintenance()

    print("isolation-ok")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        scenario(sys.argv[1])
    else:
        unittest.main()
