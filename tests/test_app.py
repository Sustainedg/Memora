"""HTTP-level checks for platform registration and administrator boundaries."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

_data_directory = tempfile.TemporaryDirectory()
_root = Path(_data_directory.name)
os.environ["BMP_DATA_DIR"] = str(_root)
os.environ["BMP_DATABASE_URL"] = (
    f"sqlite+aiosqlite:///{(_root / 'platform.db').as_posix()}"
)
os.environ["BMP_SECRET_KEY"] = "test-only-platform-signing-secret"

from fastapi.testclient import TestClient

app = None


def setUpModule() -> None:
    global app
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

    def test_package_management_requires_admin(self) -> None:
        response = self.client.post(
            "/api/installation/upgrade",
            headers={"Authorization": f"Bearer {self.member_token}"},
        )
        self.assertEqual(response.status_code, 403)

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
            "/api/setup/config", headers=headers, json={"database_url": "sqlite:///other.db"}
        )
        self.assertEqual(rejected.status_code, 422)

    def test_workspace_summary_reports_uninstalled_runtime(self) -> None:
        response = self.client.get(
            "/api/dashboard", headers={"Authorization": f"Bearer {self.member_token}"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["runtime"]["running"])
        self.assertEqual(response.json()["notes"], 0)

    def test_graph_and_note_routes_are_workspace_scoped(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        response = self.client.get("/api/workspace/graph", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"nodes": [], "edges": []})
        note = self.client.get("/api/workspace/notes/../config/config.json", headers=headers)
        self.assertEqual(note.status_code, 404)
        unauthenticated = self.client.get("/api/workspace/graph")
        self.assertEqual(unauthenticated.status_code, 401)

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
            json={"content": "# Updated\n", "expected_sha256": created.json()["sha256"]},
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

    def test_admin_overview_aggregates_workspaces_and_is_forbidden_to_members(
        self,
    ) -> None:
        with patch(
            "basic_memory_platform.manager.installation_status",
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
