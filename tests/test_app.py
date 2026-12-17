"""HTTP-level checks for platform registration and administrator boundaries."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

_data_directory = tempfile.TemporaryDirectory()
_root = Path(_data_directory.name)
os.environ["BMP_DATA_DIR"] = str(_root)
os.environ["BMP_DATABASE_URL"] = (
    f"sqlite+aiosqlite:///{(_root / 'platform.db').as_posix()}"
)
os.environ["BMP_SECRET_KEY"] = "test-only-platform-signing-secret"

app = None


def setUpModule() -> None:
    global app
    from basic_memory_platform.infrastructure.db.session import upgrade_database

    asyncio.run(upgrade_database())
    from basic_memory_platform.app import app as platform_app

    app = platform_app


class PlatformAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()
        first = cls.client.post(
            "/api/register",
            json={"email": "admin@example.com", "password": "correct horse battery"},
        )
        cls.admin_token = first.json()["access_token"]
        second = cls.client.post(
            "/api/register",
            json={"email": "member@example.com", "password": "another secure phrase"},
        )
        cls.member_token = second.json()["access_token"]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_context.__exit__(None, None, None)
        _data_directory.cleanup()

    def test_first_account_is_admin_and_later_accounts_are_not(self) -> None:
        admin = self.client.get(
            "/api/me", headers={"Authorization": f"Bearer {self.admin_token}"}
        )
        member = self.client.get(
            "/api/me", headers={"Authorization": f"Bearer {self.member_token}"}
        )
        self.assertTrue(admin.json()["is_admin"])
        self.assertFalse(member.json()["is_admin"])

    def test_registration_password_minimum(self) -> None:
        credentials = {"email": "boundary@example.com", "password": "12345678"}
        self.assertEqual(
            self.client.post("/api/register", json=credentials).status_code, 422
        )
        credentials["password"] = "123456789"
        self.assertEqual(
            self.client.post("/api/register", json=credentials).status_code, 200
        )
        self.assertEqual(
            self.client.post("/api/login", json=credentials).status_code, 200
        )

    def test_package_management_requires_admin(self) -> None:
        response = self.client.post(
            "/api/installation/upgrade",
            headers={"Authorization": f"Bearer {self.member_token}"},
        )
        self.assertEqual(response.status_code, 403)

    def test_installation_returns_immediately_and_is_observable(self) -> None:
        headers = {"Authorization": f"Bearer {self.admin_token}"}
        member = {"Authorization": f"Bearer {self.member_token}"}
        finish = asyncio.Event()

        async def installer(root, *, version, progress):
            progress("installing", "", 3, 12)
            await asyncio.wait_for(finish.wait(), timeout=5)
            return version

        with patch(
            "basic_memory_platform.application.installations.install_or_upgrade",
            side_effect=installer,
        ):
            try:
                response = self.client.post(
                    "/api/installation/install?version=1.1.0", headers=headers
                )
                self.assertEqual(response.status_code, 202)
                for auth in [headers, member]:
                    job = self.client.get("/api/installation/job", headers=auth)
                    self.assertEqual(job.headers["cache-control"], "no-store")
                    self.assertEqual(job.json()["id"], response.json()["id"])
                    self.assertEqual(job.json()["events"][-1]["completed"], 3)
                self.assertEqual(
                    self.client.post(
                        "/api/installation/upgrade", headers=headers
                    ).status_code,
                    409,
                )
                self.assertEqual(
                    self.client.get("/api/installation/job").status_code, 401
                )
                self.assertEqual(
                    self.client.get("/api/workspace/graph", headers=member).status_code,
                    200,
                )
            finally:
                self.client.portal.call(finish.set)
            self.client.portal.call(asyncio.wait_for, app.state.installations._task, 2)
            self.assertEqual(
                self.client.get("/api/installation/job", headers=headers).json()[
                    "status"
                ],
                "succeeded",
            )

    def test_embedding_credentials_remain_workspace_scoped_and_hidden(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        saved = self.client.put(
            "/api/setup/embedding",
            headers=headers,
            json={
                "provider": "openai",
                "model": "text-embedding-3-small",
                "api_key": "member-private-key",
            },
        )
        self.assertEqual(saved.status_code, 200)
        member_settings = self.client.get(
            "/api/setup/embedding", headers=headers
        ).json()
        admin_settings = self.client.get(
            "/api/setup/embedding",
            headers={"Authorization": f"Bearer {self.admin_token}"},
        ).json()
        self.assertTrue(member_settings["key_saved"])
        self.assertNotIn("api_key", member_settings)
        self.assertFalse(admin_settings["configured"])

    def test_workspace_settings_save_and_validate_supported_fields(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        saved = self.client.put(
            "/api/setup/config",
            headers=headers,
            json={"default_search_type": "hybrid", "read_only": True},
        )
        self.assertEqual(saved.status_code, 200)
        settings = self.client.get("/api/setup/config", headers=headers).json()
        self.assertEqual(settings["default_search_type"], "hybrid")
        self.assertTrue(settings["read_only"])
        rejected = self.client.put(
            "/api/setup/config",
            headers=headers,
            json={"database_url": "sqlite:///other.db"},
        )
        self.assertEqual(rejected.status_code, 422)

    def test_project_and_note_access_stays_inside_the_authenticated_workspace(
        self,
    ) -> None:
        member_headers = {"Authorization": f"Bearer {self.member_token}"}
        admin_headers = {"Authorization": f"Bearer {self.admin_token}"}
        projects = self.client.get("/api/workspace/projects", headers=member_headers)
        self.assertEqual(projects.status_code, 200)
        private_project = projects.json()[0]

        created = self.client.post(
            "/api/workspace/projects",
            headers=member_headers,
            json={"name": "Member research"},
        )
        self.assertEqual(created.status_code, 201)
        project_id = created.json()["id"]
        note = self.client.post(
            f"/api/workspace/projects/{project_id}/notes?path=private.md",
            headers=member_headers,
            json={"content": "member-only content"},
        )
        self.assertEqual(note.status_code, 200)
        own_read = self.client.get(
            f"/api/workspace/projects/{project_id}/notes/private.md",
            headers=member_headers,
        )
        self.assertEqual(own_read.json()["content"], "member-only content")

        cross_workspace_read = self.client.get(
            f"/api/workspace/projects/{project_id}/notes/private.md",
            headers=admin_headers,
        )
        cross_workspace_default_read = self.client.get(
            f"/api/workspace/projects/{private_project['id']}/notes/private.md",
            headers=admin_headers,
        )
        self.assertEqual(cross_workspace_read.status_code, 404)
        self.assertEqual(cross_workspace_default_read.status_code, 404)

    def test_same_path_in_two_projects_and_default_switch(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        base = "/api/workspace/projects"
        active = self.client.get(base, headers=headers).json()
        original = next(p["id"] for p in active if p["is_default"])
        projects = {}
        for name in ("Alpha", "Beta"):
            result = self.client.post(base, headers=headers, json={"name": name})
            self.assertEqual(result.status_code, 201)
            self.assertEqual(result.json()["visibility"], "user_private")
            project_id = result.json()["id"]
            projects[name] = project_id
            for path in ("same.md", f"{name}.md"):
                saved = self.client.post(
                    f"{base}/{project_id}/notes",
                    headers=headers,
                    params={"path": path},
                    json={"content": name},
                )
                self.assertEqual(saved.status_code, 200)
        try:
            for name, project_id in projects.items():
                url = f"{base}/{project_id}"
                self.assertEqual(
                    self.client.put(f"{url}/default", headers=headers).status_code, 200
                )
                note = self.client.get("/api/workspace/notes/same.md", headers=headers)
                self.assertEqual(note.json()["content"], name)
                graph = self.client.get("/api/workspace/graph", headers=headers).json()
                self.assertEqual(
                    {n["path"] for n in graph["nodes"]}, {"same.md", f"{name}.md"}
                )
                self.assertEqual(
                    self.client.delete(url, headers=headers).status_code, 409
                )
        finally:
            reset = self.client.put(f"{base}/{original}/default", headers=headers)
            self.assertEqual(reset.status_code, 200)
        for name, project_id in projects.items():
            url = f"{base}/{project_id}"
            note = self.client.get(f"{url}/notes/same.md", headers=headers)
            self.assertEqual(note.json()["content"], name)
            graph = self.client.get(f"{url}/graph", headers=headers).json()
            self.assertEqual(
                {n["path"] for n in graph["nodes"]}, {"same.md", f"{name}.md"}
            )
            summary = self.client.get(
                "/api/dashboard", headers=headers, params={"project_id": project_id}
            ).json()
            self.assertEqual(summary["notes"], 2)
            self.assertEqual({p["preview"] for p in summary["previews"]}, {name})
        url = f"{base}/{projects['Alpha']}"
        self.assertEqual(self.client.delete(url, headers=headers).status_code, 200)
        note_url = f"{url}/notes/same.md"
        self.assertEqual(self.client.get(note_url, headers=headers).status_code, 404)
        self.assertEqual(
            self.client.post(f"{url}/restore", headers=headers).status_code, 200
        )
        self.assertEqual(
            self.client.get(note_url, headers=headers).json()["content"], "Alpha"
        )

    def test_other_workspace_project_rejected_before_runtime_access(self) -> None:
        owner = {"Authorization": f"Bearer {self.member_token}"}
        other = {"Authorization": f"Bearer {self.admin_token}"}
        base = "/api/workspace/projects"
        project_id = self.client.get(base, headers=owner).json()[0]["id"]
        url = f"{base}/{project_id}"
        with patch("basic_memory_platform.api.workspace.ensure_api_server") as runtime:
            for method, path, body in (
                ("GET", f"/api/dashboard?project_id={project_id}", None),
                ("GET", f"/api/workspace/graph?project_id={project_id}", None),
                ("GET", f"{url}/graph", None),
                ("GET", f"{url}/memory/search", None),
                ("GET", f"/api/memory/search?project_id={project_id}", None),
                ("POST", f"{url}/notes?path=other.md", {"content": "other"}),
                ("PUT", f"{url}/default", None),
                ("DELETE", url, None),
            ):
                with self.subTest(method=method, path=path):
                    result = self.client.request(method, path, headers=other, json=body)
                    self.assertEqual(result.status_code, 404)
            runtime.assert_not_awaited()

    def test_registry_failure_does_not_block_reads_or_duplicate_create(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        base = "/api/workspace/projects"
        request = {"name": "Offline", "request_id": "1" * 36}
        with patch(
            "basic_memory_platform.application.projects.workspace_configs.sync_project_registry",
            side_effect=OSError("unavailable"),
        ) as publish:
            created = self.client.post(base, headers=headers, json=request)
            self.assertEqual(created.status_code, 201)
            retry = self.client.post(base, headers=headers, json=request)
            self.assertEqual(retry.json()["id"], created.json()["id"])
            self.assertEqual(self.client.get(base, headers=headers).status_code, 200)
            graph = self.client.get("/api/workspace/graph", headers=headers)
            self.assertEqual(graph.status_code, 200)
            self.assertEqual(publish.await_count, 1)
            self.assertEqual(
                self.client.post(base + "/sync", headers=headers).status_code, 503
            )
        result = self.client.post(base + "/sync", headers=headers)
        self.assertEqual(result.json(), {"synced": False})
        self.assertTrue(
            self.client.get("/api/dashboard", headers=headers).json()["sync_pending"]
        )

    def test_revision_read_restore_and_project_scope(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        other = {"Authorization": f"Bearer {self.admin_token}"}
        base = "/api/workspace/projects"
        project = self.client.post(
            base, headers=headers, json={"name": "Versions"}
        ).json()
        url = base + "/" + project["id"]
        name = "folder/entry.md"
        saved = self.client.post(
            url + "/notes",
            headers=headers,
            params={"path": name},
            json={"content": "first"},
        )
        note = url + "/notes/" + name
        result = self.client.put(
            note,
            headers=headers,
            json={"content": "next", "expected_sha256": saved.json()["sha256"]},
        )
        self.assertEqual(result.status_code, 200)
        history = url + "/history"
        records = self.client.get(
            history, headers=headers, params={"path": name}
        ).json()
        self.assertEqual(len(records), 1)
        params = {"path": name, "revision": records[0]["id"]}
        self.assertEqual(
            self.client.get(history, headers=other, params=params).status_code, 404
        )
        old = self.client.get(history, headers=headers, params=params).json()["content"]
        self.assertEqual(old, "first")
        restored = self.client.put(
            note,
            headers=headers,
            json={"content": old, "expected_sha256": result.json()["sha256"]},
        )
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(
            self.client.get(note, headers=headers).json()["sha256"],
            saved.json()["sha256"],
        )
        self.assertEqual(
            len(
                self.client.get(history, headers=headers, params={"path": name}).json()
            ),
            2,
        )

    def test_settings_batch_validates_before_writing_and_hides_secrets(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        payload = {"values": {"index_delay": 0}, "reranker_api_key": "test-only"}
        self.assertEqual(
            self.client.put(
                "/api/setup/settings", headers=headers, json=payload
            ).status_code,
            422,
        )

        def read():
            return self.client.get("/api/setup/config", headers=headers).json()

        self.assertFalse(read()["reranker_api_key_configured"])
        payload["values"]["index_delay"] = 800
        self.assertEqual(
            self.client.put(
                "/api/setup/settings", headers=headers, json=payload
            ).status_code,
            200,
        )
        saved = read()
        self.assertEqual(saved["index_delay"], 800)
        self.assertTrue(saved["reranker_api_key_configured"])
        self.assertNotIn("test-only", str(saved))
        self.assertEqual(saved["schema"].keys(), saved["editable_settings"].keys())

    def test_workspace_summary_reports_uninstalled_runtime(self) -> None:
        response = self.client.get(
            "/api/dashboard", headers={"Authorization": f"Bearer {self.member_token}"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["runtime"]["running"])
        self.assertIsInstance(response.json()["notes"], int)

    def test_graph_and_note_routes_are_workspace_scoped(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        response = self.client.get("/api/workspace/graph", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"nodes": [], "edges": []})
        note = self.client.get(
            "/api/workspace/notes/../config/config.json", headers=headers
        )
        self.assertEqual(note.status_code, 404)

    def test_missing_or_invalid_credentials_require_bearer_authentication(self) -> None:
        for value in (None, "Basic invalid", "Bearer", "Bearer invalid"):
            with self.subTest(authorization=value):
                headers = {"Authorization": value} if value else {}
                response = self.client.get("/api/workspace/graph", headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers.get("WWW-Authenticate"), "Bearer")

    def test_notes_can_be_created_read_and_updated_without_path_escape(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        created = self.client.post(
            "/api/workspace/notes",
            params={"path": "ideas/first.md"},
            headers=headers,
            json={"content": "# First\n"},
        )
        self.assertEqual(created.status_code, 200)
        content = self.client.get(
            "/api/workspace/notes/ideas/first.md", headers=headers
        ).json()
        self.assertEqual(content["content"], "# First\n")
        duplicate = self.client.post(
            "/api/workspace/notes",
            params={"path": "ideas/first.md"},
            headers=headers,
            json={"content": "overwrite"},
        )
        self.assertEqual(duplicate.status_code, 409)
        updated = self.client.put(
            "/api/workspace/notes/ideas/first.md",
            headers=headers,
            json={
                "content": "# Updated\n",
                "expected_sha256": created.json()["sha256"],
            },
        )
        self.assertEqual(updated.status_code, 200)
        stale = self.client.put(
            "/api/workspace/notes/ideas/first.md",
            headers=headers,
            json={"content": "# Stale\n", "expected_sha256": created.json()["sha256"]},
        )
        self.assertEqual(stale.status_code, 409)
        escape = self.client.post(
            "/api/workspace/notes",
            params={"path": "../escape.md"},
            headers=headers,
            json={"content": "no"},
        )
        self.assertEqual(escape.status_code, 422)

    def test_login_rejects_short_wrong_password_as_unauthorized(self) -> None:
        response = self.client.post(
            "/api/login",
            json={"email": "member@example.com", "password": "short"},
        )
        self.assertEqual(response.status_code, 401)

    def test_project_name_limit_matches_domain_validation(self) -> None:
        response = self.client.post(
            "/api/workspace/projects",
            headers={"Authorization": f"Bearer {self.member_token}"},
            json={"name": "a" * 65},
        )
        self.assertEqual(response.status_code, 422)

    def test_admin_overview_aggregates_workspaces_and_is_forbidden_to_members(
        self,
    ) -> None:
        with patch(
            "basic_memory_platform.api.admin.installation_status",
            new=AsyncMock(return_value={"installed": False, "version": None}),
        ):
            response = self.client.get(
                "/api/admin/overview",
                headers={"Authorization": f"Bearer {self.admin_token}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["users"], 2)
        self.assertEqual(response.json()["workspaces"], 2)
        self.assertEqual(response.json()["notes"], 0)
        forbidden = self.client.get(
            "/api/admin/overview",
            headers={"Authorization": f"Bearer {self.member_token}"},
        )
        self.assertEqual(forbidden.status_code, 403)


if __name__ == "__main__":
    unittest.main()
