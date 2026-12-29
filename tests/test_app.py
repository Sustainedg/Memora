"""HTTP-level checks for platform registration and administrator boundaries."""

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

_data_directory = tempfile.TemporaryDirectory()
_root = Path(_data_directory.name)
os.environ["MEMORA_DATA_DIR"] = str(_root)
os.environ["MEMORA_DATABASE_URL"] = (
    f"sqlite+aiosqlite:///{(_root / 'platform.db').as_posix()}"
)
os.environ["MEMORA_SECRET_KEY"] = "test-only-platform-signing-secret"

app = None


def setUpModule() -> None:
    global app
    from memora.infrastructure.db.session import upgrade_database

    asyncio.run(upgrade_database())
    from memora.app import app as platform_app

    app = platform_app


def project_directory(project_id: str) -> Path:
    """Read the persisted, independently stored directory for one Project."""
    with closing(sqlite3.connect(_root / "platform.db")) as database:
        row = database.execute(
            "SELECT root_path FROM project WHERE id = ?", (UUID(project_id).hex,)
        ).fetchone()
    if row is None:
        raise AssertionError(f"Missing project row: {project_id}")
    return Path(row[0])


def workspace_directory(email: str) -> Path:
    """Read the persisted storage home of one user's workspace."""
    with closing(sqlite3.connect(_root / "platform.db")) as database:
        row = database.execute(
            "SELECT w.data_dir FROM workspace w"
            " JOIN user_account u ON u.id = w.owner_id"
            " WHERE u.email = ?",
            (email,),
        ).fetchone()
    if row is None:
        raise AssertionError(f"Missing workspace row: {email}")
    return Path(row[0])


class PlatformAuthTests(unittest.TestCase):
    def test_failed_snapshot_prevents_settings_commit(self) -> None:
        headers = {"Authorization": f"Bearer {self.admin_token}"}
        url = "/api/setup/embedding"
        before = self.client.get(url, headers=headers).json()
        with patch("memora.application.indexing._save", side_effect=OSError):
            response = self.client.put(
                url,
                headers=headers,
                json={"provider": "openai", "model": "new", "rebuild": True},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get(url, headers=headers).json(), before)

    def test_vector_poll_does_not_walk_notes(self) -> None:
        headers = {"Authorization": f"Bearer {self.admin_token}"}
        pid = self.client.get("/api/workspace/projects", headers=headers).json()[0][
            "id"
        ]
        with patch.object(Path, "rglob", side_effect=AssertionError("directory scan")):
            response = self.client.get(
                "/api/workspace/vector-job?project_id=" + pid, headers=headers
            )
        self.assertEqual(response.status_code, 200)

    def test_auto_registry_only_retries_active_workspaces(self) -> None:
        from memora.api.dependencies import projects

        with patch.object(projects, "synchronize", new_callable=AsyncMock) as sync:
            with patch("memora.manager.runtime_active", return_value=False):
                self.client.portal.call(projects.sync_active)
                sync.assert_not_awaited()
            with patch("memora.manager.runtime_active", return_value=True):
                self.client.portal.call(projects.sync_active)
                self.assertGreaterEqual(sync.await_count, 1)

    def test_vector_job_scope_conflict_and_failure(self) -> None:
        owner = {"Authorization": f"Bearer {self.member_token}"}
        other = {"Authorization": f"Bearer {self.admin_token}"}
        url = "/api/workspace/vector-job"
        project = self.client.get("/api/workspace/projects", headers=owner).json()[0][
            "id"
        ]
        status = url + "?project_id=" + project
        self.assertEqual(self.client.get(status, headers=other).status_code, 404)
        self.assertEqual(
            self.client.get(url + "?project_id=invalid", headers=owner).status_code, 404
        )
        self.assertEqual(
            self.client.post(
                url, json={"full": True, "workspace_id": "x"}, headers=owner
            ).status_code,
            422,
        )
        self.assertEqual(self.client.post(url, json={"full": False}).status_code, 401)

        async def fail(*args):
            await asyncio.sleep(0.6)
            raise RuntimeError("private-error")

        with patch.object(app.state.indexing.embedding, "check", side_effect=fail):
            response = self.client.post(url, json={"full": False}, headers=owner)
            self.assertEqual(response.status_code, 202)
            read = self.client.get(status, headers=owner)
            self.assertEqual(read.headers["cache-control"], "no-store")
            self.assertEqual(read.json()["job"]["id"], response.json()["id"])
            self.assertEqual(
                self.client.post(url, json={"full": True}, headers=owner).status_code,
                409,
            )
            for _ in range(50):
                read = self.client.get(status, headers=owner)
                if read.json()["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(read.json()["job"]["status"], "failed")
            self.assertNotIn("private-error", read.text)

    def test_vector_model_validation_preserves_saved_config(self) -> None:
        from memora.application.embedding import EmbeddingCheckFailed

        owner = {"Authorization": f"Bearer {self.admin_token}"}
        url = "/api/setup/embedding"
        before = self.client.get(url, headers=owner).json()
        with patch.object(
            app.state.indexing.embedding,
            "check",
            side_effect=EmbeddingCheckFailed,
        ):
            result = self.client.put(
                "/api/setup/settings",
                headers=owner,
                json={
                    "values": {},
                    "embedding": {
                        "model": "wrong",
                        "provider": "openai",
                        "dimensions": 1024,
                        "rebuild": True,
                    },
                },
            )
            self.assertEqual(result.status_code, 202)
            project = self.client.get("/api/workspace/projects", headers=owner).json()[
                0
            ]["id"]
            for _ in range(100):
                job = self.client.get(
                    "/api/workspace/vector-job?project_id=" + project, headers=owner
                ).json()["job"]
                if job["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(job["error"], "check_failed")
            self.assertFalse(job["settings_applied"])
        self.assertEqual(before, self.client.get(url, headers=owner).json())

    def test_abandoned_index_job_requires_explicit_retry(self) -> None:
        from memora.infrastructure.index_jobs import (
            IndexJob,
            _last,
            _save,
        )

        with tempfile.TemporaryDirectory() as root:
            snapshot = Path(root) / "vector-job.json"
            job = IndexJob(full=True)
            _save(snapshot, job, Path(root))
            restored = _last(snapshot, Path(root))
            self.assertEqual(restored.id, job.id)
            self.assertEqual(restored.status, "interrupted")
            self.assertEqual(_last(snapshot, Path(root)), restored)

    def test_unmanaged_project_directory_is_reported_and_left_untouched(self) -> None:
        from memora.api.dependencies import projects

        orphan = workspace_directory("member@example.com") / "project" / "崩溃遗留"
        orphan.mkdir(parents=True, exist_ok=True)
        (orphan / "note.md").write_text("kept", "utf8")
        self.addCleanup(shutil.rmtree, orphan, True)
        with self.assertLogs(
            "memora.application.projects", level="WARNING"
        ) as captured:
            self.client.portal.call(projects.report_unmanaged)
        messages = "\n".join(captured.output)
        self.assertIn("崩溃遗留", messages)
        self.assertIn("存在未登记的项目目录", messages)
        # Reporting never claims or removes the leftover.
        self.assertEqual((orphan / "note.md").read_text("utf8"), "kept")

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

    def test_first_account_is_admin_and_later_accounts_are_not(self) -> None:
        admin = self.client.get(
            "/api/me", headers={"Authorization": f"Bearer {self.admin_token}"}
        )
        member = self.client.get(
            "/api/me", headers={"Authorization": f"Bearer {self.member_token}"}
        )
        self.assertTrue(admin.json()["is_admin"])
        self.assertFalse(member.json()["is_admin"])

    def test_profile_owner_version_and_avatar_validation(self) -> None:
        url = "/api/me/profile"
        owner = {"Authorization": f"Bearer {self.member_token}"}
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        self.assertEqual(self.client.get(url).status_code, 401)
        blank = self.client.get(url, headers=owner).json()
        self.assertEqual(
            blank, dict(display_name="", bio="", avatar_rgba="", version=0)
        )
        data = {
            **blank,
            "display_name": "小林",
            "bio": "我的简介",
            "avatar_rgba": "A" * 49152,
        }
        self.assertEqual(self.client.put(url, json=data).status_code, 401)
        for fields in (
            {"user_id": "other"},
            {"is_admin": True},
            {"email": "new@example.com"},
            {"avatar_rgba": "https://example.com/a.png"},
            {"avatar_rgba": "A" * 49151},
            {"avatar_rgba": "!" * 49152},
            {"display_name": "x" * 65},
            {"bio": "x" * 281},
            {"version": -1},
        ):
            self.assertEqual(
                self.client.put(
                    url, headers=owner, json={**data, **fields}
                ).status_code,
                422,
            )
        result = self.client.put(url, headers=owner, json=data)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), {**data, "version": 1})
        self.assertEqual(self.client.get(url, headers=owner).json(), result.json())
        self.assertEqual(self.client.get(url, headers=admin).json(), blank)
        self.assertEqual(
            self.client.put(url, headers=owner, json=data).status_code, 409
        )
        removed = {**result.json(), "avatar_rgba": ""}
        self.assertEqual(
            self.client.put(url, headers=owner, json=removed).json(),
            {**removed, "version": 2},
        )
        self.assertEqual(
            self.client.put(url, headers=owner, json=removed).status_code, 409
        )
        self.assertEqual(self.client.get(url, headers=admin).json(), blank)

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

    def test_installation_rejects_non_pinned_version_and_defaults_to_pin(self):
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        rejected = self.client.post(
            "/api/installation/install?version=0.9.0", headers=admin
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(
            rejected.json()["detail"],
            "引擎版本由平台锁定，仅支持同步当前受支持版本。",
        )
        self.assertEqual(
            self.client.post(
                "/api/installation/upgrade?version=1.0.0", headers=admin
            ).status_code,
            422,
        )

        async def succeed(root, job, *, progress, on_stage, persist, session_factory):
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=succeed,
        ):
            accepted = self.client.post("/api/installation/install", headers=admin)
            self.assertEqual(accepted.status_code, 202, accepted.text)
            self.assertEqual(accepted.json()["target"], "1.1.0")
            self.client.portal.call(asyncio.wait_for, app.state.installations._task, 2)
        job = self.client.get("/api/installation/job", headers=admin).json()
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["target"], "1.1.0")
        self.assertEqual(job["version"], "1.1.0")

    def test_engine_status_and_overview_report_pinned_sync_fields(self):
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        with patch.dict(
            os.environ,
            {"MEMORA_AUTO_SYNC_ENGINE": "", "BMP_AUTO_SYNC_ENGINE": ""},
        ):
            status = self.client.get("/api/admin/engine/status", headers=admin)
            overview = self.client.get("/api/admin/overview", headers=admin)
            catalog = self.client.get("/api/installation", headers=admin)
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(overview.status_code, 200, overview.text)
        self.assertEqual(catalog.status_code, 200, catalog.text)
        body = status.json()
        self.assertEqual(body["pinned_version"], "1.1.0")
        self.assertIsInstance(body["sync_required"], bool)
        self.assertEqual(body["sync_required"], body["environment"]["sync_required"])
        self.assertEqual(body["environment"]["pinned_version"], "1.1.0")
        self.assertFalse(body["auto_sync_enabled"])
        memory = overview.json()["basic_memory"]
        self.assertEqual(memory["pinned_version"], "1.1.0")
        self.assertIsInstance(memory["sync_required"], bool)
        self.assertIn("environment", memory)
        self.assertIn("maintenance", memory)
        self.assertEqual(catalog.json()["versions"], ["1.1.0"])
        self.assertEqual(catalog.json()["latest_version"], "1.1.0")

    def test_cancel_api_only_works_during_candidate_install(self) -> None:
        from memora.infrastructure.project_storage import RuntimeEnvironments

        admin = {"Authorization": f"Bearer {self.admin_token}"}
        member = {"Authorization": f"Bearer {self.member_token}"}
        layout = RuntimeEnvironments.for_root(_root)
        layout.ensure_environments_root()
        candidate_id = str(uuid4())
        candidate = layout.environment_root(candidate_id)
        candidate.mkdir(parents=True)

        self.assertEqual(
            self.client.post("/api/installation/cancel", headers=admin).status_code,
            409,
        )
        self.assertEqual(self.client.post("/api/installation/cancel").status_code, 401)
        entered = asyncio.Event()

        async def installer(root, job, *, progress, on_stage, persist, session_factory):
            job.stage = "candidate_install"
            job.candidate_environment_id = candidate_id
            on_stage("candidate_install")
            await persist()
            entered.set()
            await asyncio.Event().wait()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=installer,
        ):
            started = self.client.post(
                "/api/installation/upgrade?version=1.1.0", headers=admin
            )
            self.assertEqual(started.status_code, 202, started.text)
            self.client.portal.call(asyncio.wait_for, entered.wait(), 2)
            self.assertEqual(
                self.client.post(
                    "/api/installation/cancel", headers=member
                ).status_code,
                403,
            )
            cancelled = self.client.post("/api/installation/cancel", headers=admin)
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(cancelled.headers["cache-control"], "no-store")
            body = cancelled.json()
            self.assertEqual(body["status"], "failed")
            self.assertEqual(body["error"], "cancelled")
            self.assertEqual(body["failed_stage"], "candidate_install")
        self.assertFalse(candidate.exists())
        job = self.client.get("/api/installation/job", headers=admin)
        self.assertEqual(job.headers["cache-control"], "no-store")
        self.assertEqual(job.json()["error"], "cancelled")
        self.assertEqual(
            self.client.post("/api/installation/cancel", headers=admin).status_code,
            409,
        )

        # After cancellation a fresh submission is accepted again.
        async def succeed(root, job, *, progress, on_stage, persist, session_factory):
            job.status = "succeeded"
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=succeed,
        ):
            again = self.client.post(
                "/api/installation/upgrade?version=1.1.0", headers=admin
            )
            self.assertEqual(again.status_code, 202, again.text)
            self.client.portal.call(asyncio.wait_for, app.state.installations._task, 2)
        self.assertEqual(
            self.client.get("/api/installation/job", headers=admin).json()["status"],
            "succeeded",
        )

    def test_cancel_api_is_refused_after_backup_stage_started(self) -> None:
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def installer(root, job, *, progress, on_stage, persist, session_factory):
            job.stage = "backup_verification"
            job.maintenance = True
            on_stage("backup_verification")
            await persist()
            entered.set()
            await finish.wait()
            job.status = "succeeded"
            job.stage = "completed"
            job.maintenance = False
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=installer,
        ):
            try:
                started = self.client.post(
                    "/api/installation/upgrade?version=1.1.0", headers=admin
                )
                self.assertEqual(started.status_code, 202, started.text)
                self.client.portal.call(asyncio.wait_for, entered.wait(), 2)
                refused = self.client.post("/api/installation/cancel", headers=admin)
                self.assertEqual(refused.status_code, 409)
            finally:
                self.client.portal.call(finish.set)
                self.client.portal.call(
                    asyncio.wait_for, app.state.installations._task, 2
                )
        self.assertEqual(
            self.client.get("/api/installation/job", headers=admin).json()["status"],
            "succeeded",
        )

    def test_installation_returns_immediately_and_is_observable(self) -> None:
        headers = {"Authorization": f"Bearer {self.admin_token}"}
        member = {"Authorization": f"Bearer {self.member_token}"}
        finish = asyncio.Event()

        async def installer(root, job, *, progress, on_stage, persist, session_factory):
            progress("installing", "", 3, 12)
            await asyncio.wait_for(finish.wait(), timeout=5)
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=installer,
        ):
            try:
                response = self.client.post(
                    "/api/installation/install?version=1.1.0", headers=headers
                )
                self.assertEqual(response.status_code, 202)
                job = self.client.get("/api/installation/job", headers=headers)
                self.assertEqual(job.headers["cache-control"], "no-store")
                self.assertEqual(job.json()["id"], response.json()["id"])
                self.assertEqual(job.json()["events"][-1]["completed"], 3)
                self.assertEqual(
                    self.client.get(
                        "/api/installation/job", headers=member
                    ).status_code,
                    403,
                )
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

    def test_engine_switch_api_idempotency_permissions_and_no_side_effects(
        self,
    ) -> None:
        from memora import manager
        from memora.infrastructure.runtime import packages

        admin = {"Authorization": f"Bearer {self.admin_token}"}
        member = {"Authorization": f"Bearer {self.member_token}"}
        finish = asyncio.Event()

        async def installer(root, job, *, progress, on_stage, persist, session_factory):
            on_stage("candidate_install")
            await asyncio.wait_for(finish.wait(), timeout=5)
            job.status = "succeeded"
            job.version = job.target
            job.stage = "completed"
            await persist()

        with patch(
            "memora.application.engine_switch.execute_switch",
            side_effect=installer,
        ):
            try:
                first = self.client.post(
                    "/api/installation/upgrade?version=1.1.0",
                    headers={**admin, "Idempotency-Key": "retry-key-1"},
                )
                self.assertEqual(first.status_code, 202, first.text)
                repeated = self.client.post(
                    "/api/installation/upgrade?version=1.1.0",
                    headers={**admin, "Idempotency-Key": "retry-key-1"},
                )
                self.assertEqual(repeated.status_code, 202)
                self.assertEqual(repeated.json()["id"], first.json()["id"])
                conflict = self.client.post(
                    "/api/installation/upgrade?version=1.1.0",
                    headers={**admin, "Idempotency-Key": "other-key"},
                )
                self.assertEqual(conflict.status_code, 409)
                self.assertEqual(
                    self.client.post("/api/installation/upgrade").status_code, 401
                )
                self.assertEqual(
                    self.client.post(
                        "/api/installation/upgrade", headers=member
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.get("/api/installation/job").status_code, 401
                )
                self.assertEqual(
                    self.client.get(
                        "/api/installation/job", headers=member
                    ).status_code,
                    403,
                )
                with (
                    patch.object(
                        manager,
                        "ensure_api_server",
                        new=AsyncMock(side_effect=AssertionError("engine started")),
                    ),
                    patch.object(
                        packages,
                        "releases",
                        new=AsyncMock(side_effect=AssertionError("network used")),
                    ),
                ):
                    status = self.client.get("/api/admin/engine/status", headers=admin)
                    job = self.client.get("/api/installation/job", headers=admin)
                    compatibility = self.client.get(
                        "/api/admin/engine/compatibility", headers=admin
                    )
                for response in (status, job, compatibility):
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertNotIn(str(_root), response.text)
                    self.assertNotIn("test-only-platform-signing-secret", response.text)
                body = status.json()
                self.assertIn("environment", body)
                self.assertIn("maintenance", body)
                self.assertIn("context", body)
                self.assertNotIn("path", json.dumps(body["environment"]))
                with patch.object(packages, "releases", new=AsyncMock(return_value=[])):
                    catalog = self.client.get("/api/installation", headers=admin)
                local = self.client.get("/api/installation/local", headers=admin)
                for response in (catalog, local):
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(
                    self.client.get("/api/installation", headers=member).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.get(
                        "/api/installation/local", headers=member
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.get(
                        "/api/admin/engine/status", headers=member
                    ).status_code,
                    403,
                )
            finally:
                self.client.portal.call(finish.set)
            self.client.portal.call(asyncio.wait_for, app.state.installations._task, 2)

    def test_switch_maintenance_blocks_real_writes_and_reports_status(self) -> None:
        from memora import manager

        member = {"Authorization": f"Bearer {self.member_token}"}
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        project = self.client.get("/api/workspace/projects", headers=member).json()[0][
            "id"
        ]
        path = {"path": "维护窗口测试.md"}
        created = self.client.post(
            f"/api/workspace/projects/{project}/notes",
            params=path,
            json={"content": "# 切换前\n"},
            headers=member,
        )
        self.assertEqual(created.status_code, 200, created.text)
        manager.enter_switch_maintenance()
        try:
            blocked = self.client.post(
                f"/api/workspace/projects/{project}/notes",
                params={"path": "维护窗口新写入.md"},
                json={"content": "# 应被拒绝\n"},
                headers=member,
            )
            self.assertEqual(blocked.status_code, 409)
            updated = self.client.put(
                f"/api/workspace/projects/{project}/notes/{path['path']}",
                json={
                    "content": "# 维护中修改\n",
                    "expected_sha256": created.json()["sha256"],
                },
                headers=member,
            )
            self.assertEqual(updated.status_code, 409)
            status = self.client.get("/api/admin/engine/status", headers=admin)
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()["maintenance"])
            refused = self.client.post(
                "/api/installation/upgrade?version=1.1.0", headers=admin
            )
            self.assertEqual(refused.status_code, 409)
        finally:
            manager.leave_switch_maintenance()
        allowed = self.client.put(
            f"/api/workspace/projects/{project}/notes/{path['path']}",
            json={
                "content": "# 维护结束\n",
                "expected_sha256": created.json()["sha256"],
            },
            headers=member,
        )
        self.assertEqual(allowed.status_code, 200, allowed.text)

    def test_switch_maintenance_blocks_settings_agent_and_registration_writes(
        self,
    ) -> None:
        from memora import manager

        member = {"Authorization": f"Bearer {self.member_token}"}
        workspace = workspace_directory("member@example.com")
        config_file = workspace / "config" / "basic-memory" / "config.json"
        config_before = config_file.read_bytes() if config_file.exists() else None
        project_container = workspace / "project"
        project_entries_before = (
            sorted(item.name for item in project_container.iterdir())
            if project_container.is_dir()
            else []
        )

        def counts() -> dict[str, int]:
            with closing(sqlite3.connect(_root / "platform.db")) as db:
                return {
                    table: int(
                        db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    )
                    for table in (
                        "user_account",
                        "workspace",
                        "project",
                        "agent",
                    )
                }

        before_counts = counts()
        manager.enter_switch_maintenance()
        try:
            email = f"blocked-{uuid4()}@example.com"
            responses = [
                self.client.put(
                    "/api/setup/embedding",
                    headers=member,
                    json={"provider": "openai", "model": "text-embedding-3-small"},
                ),
                self.client.put(
                    "/api/setup/config",
                    headers=member,
                    json={"default_search_type": "hybrid"},
                ),
                self.client.put(
                    "/api/setup/settings",
                    headers=member,
                    json={"values": {"index_delay": 800}},
                ),
                self.client.post(
                    "/api/workspace/agents",
                    headers=member,
                    json={"name": "BlockedAgent", "request_id": str(uuid4())},
                ),
                self.client.post(
                    "/api/register",
                    json={
                        "email": email,
                        "password": "temporary-example",
                    },
                ),
            ]
        finally:
            manager.leave_switch_maintenance()
        for response in responses:
            self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            config_file.read_bytes() if config_file.exists() else None,
            config_before,
        )
        self.assertEqual(
            sorted(item.name for item in project_container.iterdir())
            if project_container.is_dir()
            else [],
            project_entries_before,
        )
        self.assertEqual(counts(), before_counts)
        self.assertIsNone(
            self.client.post(
                "/api/login",
                json={
                    "email": email,
                    "password": "temporary-example",
                },
            )
            .json()
            .get("access_token")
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
        from memora.api.dependencies import projects as project_service

        with (
            patch.object(
                project_service.engine.runtime, "ensure_ready", new_callable=AsyncMock
            ) as runtime,
            patch.object(
                project_service.engine.search, "search", new_callable=AsyncMock
            ) as search,
        ):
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
            search.assert_not_awaited()

    def test_registry_failure_does_not_block_reads_or_duplicate_create(self) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        base = "/api/workspace/projects"
        request = {"name": "Offline", "request_id": "1" * 36}
        from memora.api.dependencies import projects as project_service

        with patch.object(
            project_service.engine.registry,
            "publish_projects",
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

    def test_missing_directory_keeps_workspace_pending_and_sync_is_recoverable(
        self,
    ) -> None:
        headers = {"Authorization": f"Bearer {self.member_token}"}
        base = "/api/workspace/projects"
        created = self.client.post(
            base, headers=headers, json={"name": "临时项目", "request_id": "2" * 36}
        )
        self.assertEqual(created.status_code, 201)
        root = Path(workspace_directory("member@example.com")) / "project" / "临时项目"
        self.assertTrue(root.is_dir())
        # Rename the directory away instead of deleting it: restoring through a
        # rename keeps the filesystem identity, so the fixture does not look
        # like a replaced directory to the ownership evidence check.
        away = root.parent / "临时项目-暂离"
        root.rename(away)
        self.addCleanup(lambda: away.rename(root))

        # Synchronizing reports a recoverable conflict instead of a 500.
        result = self.client.post(base + "/sync", headers=headers)
        self.assertEqual(result.status_code, 409)
        self.assertIn("missing", result.json()["detail"].lower())
        # The workspace stays pending so the next attempt retries it.
        with closing(sqlite3.connect(_root / "platform.db")) as database:
            pending = database.execute(
                "SELECT w.sync_pending FROM workspace w"
                " JOIN user_account u ON u.id = w.owner_id"
                " WHERE u.email = ?",
                ("member@example.com",),
            ).fetchone()
        self.assertEqual(pending, (1,))
        # The healthy projects stay usable while the broken one is pending.
        self.assertEqual(self.client.get(base, headers=headers).status_code, 200)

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
            "memora.api.admin.installation_status",
            new=AsyncMock(return_value={"installed": False, "version": None}),
        ):
            response = self.client.get(
                "/api/admin/overview",
                headers={"Authorization": f"Bearer {self.admin_token}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["users"], 2)
        self.assertEqual(response.json()["workspaces"], 2)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["projects"], 2)
        self.assertNotIn("recent", response.json())
        self.assertEqual(response.json()["notes"], 0)
        forbidden = self.client.get(
            "/api/admin/overview",
            headers={"Authorization": f"Bearer {self.member_token}"},
        )
        self.assertEqual(forbidden.status_code, 403)

    def _storage_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.member_token}"}

    def test_engine_compatibility_records_are_administrator_only(self) -> None:
        url = "/api/admin/engine/compatibility"
        admin = {"Authorization": f"Bearer {self.admin_token}"}
        response = self.client.get(url, headers=admin)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {"records": [], "invalid": False})
        self.assertEqual(self.client.get(url).status_code, 401)
        forbidden = self.client.get(
            url, headers={"Authorization": f"Bearer {self.member_token}"}
        )
        self.assertEqual(forbidden.status_code, 403)

    def test_workspace_storage_reports_relative_paths_and_statuses(self) -> None:
        """The human storage view never leaks absolute paths and never starts engines."""
        from memora.manager import runtime_active

        workspace = workspace_directory("member@example.com")
        response = self.client.get(
            "/api/workspace/storage", headers=self._storage_headers()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        # Registration state is observable without starting the engine.
        self.assertFalse(runtime_active(workspace / "config" / "basic-memory"))
        self.assertTrue(body["sync_pending"])
        entries = body["projects"]
        self.assertTrue(entries)
        entry = next(item for item in entries if item["name"] == "个人知识库")
        self.assertTrue(entry["is_default"])
        self.assertEqual(entry["archived"], False)
        expected_root = f"users/{body['user_id']}/project/个人知识库"
        self.assertEqual(body["sync_root"], f"users/{body['user_id']}/project")
        self.assertEqual(entry["path"], expected_root)
        self.assertEqual(entry["directory_status"], "ready")
        self.assertIn(entry["registration"], {"registered", "unregistered"})
        self.assertFalse(body["shared_engine"])
        self.assertEqual(len({item["path"] for item in entries}), len(entries))
        for item in entries:
            self.assertTrue(item["path"].startswith(body["sync_root"] + "/"))
            self.assertIn(item["directory_status"], {"ready", "missing", "conflict"})
            if item["archived"]:
                self.assertEqual(item["registration"], "archived")
            else:
                self.assertIn(item["registration"], {"registered", "unregistered"})
        # No absolute path anywhere in the payload.
        self.assertNotIn(str(workspace), response.text)
        self.assertNotIn(_root.as_posix(), response.text)
        self.assertNotIn("\\\\", response.text)
        self.assertNotIn("E:", response.text)
        self.assertNotIn("C:", response.text)

    def test_workspace_storage_flags_missing_directory(self) -> None:
        headers = self._storage_headers()
        created = self.client.post(
            "/api/workspace/projects", headers=headers, json={"name": "演练缺失"}
        )
        self.assertEqual(created.status_code, 201)
        directory = created.json()["id"]
        before = self.client.get("/api/workspace/storage", headers=headers).json()
        entry = next(item for item in before["projects"] if item["id"] == directory)
        self.assertEqual(entry["directory_status"], "ready")
        absolute = _root / Path(entry["path"])
        self.assertTrue(absolute.is_dir())
        absolute.rmdir()
        self.addCleanup(lambda: absolute.mkdir(exist_ok=True))
        after = self.client.get("/api/workspace/storage", headers=headers).json()
        target = next(item for item in after["projects"] if item["id"] == directory)
        self.assertEqual(target["directory_status"], "missing")
        self.assertTrue(target["path"])
        self.assertTrue(after["sync_pending"])
        hint = target.get("hint")
        self.assertIn("相对路径", hint)
        self.assertIn("暂停同步", hint)
        self.assertIn("挂载", hint)
        self.assertIn("恢复原目录", hint)
        self.assertIn("原始文件", hint)
        self.assertNotIn("可在原位置重建该文件夹", hint)
        self.assertNotIn("删除登记后重建项目", hint)
        self.assertNotIn(str(absolute), hint)
        self.assertNotIn(str(after["projects"][0]["path"]), hint)

    def test_workspace_storage_marks_archived_projects_as_archived(self) -> None:
        headers = self._storage_headers()
        created = self.client.post(
            "/api/workspace/projects", headers=headers, json={"name": "归档目录"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        project_id = created.json()["id"]
        archived = self.client.delete(
            f"/api/workspace/projects/{project_id}", headers=headers
        )
        self.assertEqual(archived.status_code, 200, archived.text)
        body = self.client.get("/api/workspace/storage", headers=headers).json()
        target = next(item for item in body["projects"] if item["id"] == project_id)
        self.assertTrue(target["archived"])
        self.assertEqual(target["registration"], "archived")
        self.assertEqual(target["directory_status"], "ready")
        self.assertFalse(target["is_default"])
        self.assertEqual(target["hint"], "")

    def test_workspace_storage_reads_the_engine_registry_once_per_request(
        self,
    ) -> None:
        headers = self._storage_headers()
        for name in ("批量读取一", "批量读取二"):
            created = self.client.post(
                "/api/workspace/projects", headers=headers, json={"name": name}
            )
            self.assertEqual(created.status_code, 201, created.text)
        from memora.infrastructure.engines.basic_memory import db_inspector

        calls = 0
        original = db_inspector.read_project_registry

        async def counting(storage, config):
            nonlocal calls
            calls += 1
            return await original(storage, config)

        with patch.object(db_inspector, "read_project_registry", side_effect=counting):
            body = self.client.get("/api/workspace/storage", headers=headers).json()
        ready = [
            item
            for item in body["projects"]
            if item["directory_status"] == "ready" and not item["archived"]
        ]
        self.assertGreaterEqual(len(ready), 2)
        self.assertEqual(calls, 1)

    def test_workspace_storage_requires_authentication_and_scopes_to_owner(
        self,
    ) -> None:
        anonymous = self.client.get("/api/workspace/storage")
        self.assertEqual(anonymous.status_code, 401)
        admin = self.client.get(
            "/api/workspace/storage",
            headers={"Authorization": f"Bearer {self.admin_token}"},
        )
        self.assertEqual(admin.status_code, 200)
        admin_body = admin.json()
        self.assertTrue(admin_body["projects"])
        member_body = self.client.get(
            "/api/workspace/storage", headers=self._storage_headers()
        ).json()
        self.assertNotEqual(admin_body["user_id"], member_body["user_id"])
        self.assertNotEqual(admin_body["sync_root"], member_body["sync_root"])
        self.assertTrue(admin_body["sync_root"].startswith("users/"))
        for item in admin_body["projects"]:
            self.assertTrue(item["path"].startswith(admin_body["sync_root"] + "/"))


def tearDownModule() -> None:
    try:
        # A live engine test may leave a real Basic Memory process holding the
        # workspace database open; stop it before the directory is removed.
        from memora.manager import stop_workspace_apis

        asyncio.run(stop_workspace_apis())
    except BaseException:  # noqa: BLE001 - teardown must never mask test results
        pass
    # On Windows, terminate_process returns before the OS releases the
    # engine's memory.db handle; retrying the removal for a few seconds
    # reliably clears it (verified: attempt 1 always succeeds).
    for attempt in range(10):
        try:
            _data_directory.cleanup()
            return
        except (PermissionError, OSError):
            if attempt == 9:
                raise
            time.sleep(0.5)


class PrivateAgentTests(unittest.TestCase):
    management = "/api/workspace/agents"
    discovery = "/api/agent/v1/projects"
    projects = "/api/workspace/projects"

    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.owner = self.register()
        self.other = self.register()

    def register(self):
        token = self.client.post(
            "/api/register",
            json={"email": f"{uuid4()}@example.com", "password": "temporary-example"},
        ).json()["access_token"]
        return {"Authorization": "Bearer " + token}

    def agent(self, name, owner=None):
        owner = owner or self.owner
        data = {"name": name, "request_id": str(uuid4())}
        result = self.client.post(self.management, headers=owner, json=data)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(
            self.client.post(self.management, headers=owner, json=data).json(),
            result.json(),
        )
        control = self.management + "/" + result.json()["id"]
        key = self.client.post(control + "/credentials", headers=owner)
        self.assertEqual(key.headers["cache-control"], "no-store")
        return (
            control,
            result.json()["project_id"],
            {"Authorization": "Bearer " + key.json()["token"]},
            key.json()["credential_id"],
        )

    def write(self, pid, auth, content):
        response = self.client.post(
            f"{self.discovery}/{pid}/notes?path=same.md",
            headers=auth,
            json={"content": content},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["sha256"]

    def shared(self):
        data = dict(name="Team", shared=True, request_id=str(uuid4()))
        result = self.client.post(self.projects, headers=self.owner, json=data)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(
            self.client.post(self.projects, headers=self.owner, json=data).json(),
            result.json(),
        )
        self.assertEqual(
            self.client.post(
                self.projects, headers=self.owner, json={**data, "shared": False}
            ).status_code,
            409,
        )
        return result.json()["id"]

    def grant(self, pid, control, access, version, status=204):
        url = f"{self.projects}/{pid}/members/" + control.split("/")[-1]
        response = self.client.put(
            url, headers=self.owner, json=dict(access=access, version=version)
        )
        self.assertEqual(response.status_code, status, response.text)

    def test_personal_overview_scopes_projects_links_and_credentials(self):
        url = "/api/workspace/overview"
        control, pid, agent, key = self.agent("One")
        _, foreign, other, _ = self.agent("Two", self.other)
        self.write(pid, agent, "private body [[same]] [[same]] [[missing]]")
        self.write(foreign, other, "other body")
        shared = self.shared()
        saved = self.client.post(
            f"{self.projects}/{shared}/notes?path=same.md",
            headers=self.owner,
            json={"content": "another project"},
        )
        self.assertEqual(saved.status_code, 200)
        for headers in (agent, {}):
            self.assertEqual(self.client.get(url, headers=headers).status_code, 401)
            self.assertEqual(
                self.client.get("/api/me/profile", headers=headers).status_code, 401
            )
        response = self.client.get(
            url, headers=self.owner, params={"workspace_id": foreign}
        )
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(data["projects"], 3)
        self.assertEqual(data["notes"], 2)
        self.assertEqual(data["links"], 1)
        self.assertEqual(data["credentials"], 1)
        self.assertEqual({n["project_id"] for n in data["recent"]}, {pid, shared})
        self.assertNotIn(foreign, response.text)
        self.assertNotIn("body", response.text)
        self.assertNotIn(key, response.text)
        self.client.delete(control + "/credentials/" + key, headers=self.owner)
        self.client.delete(self.projects + "/" + shared, headers=self.owner)
        updated = self.client.get(url, headers=self.owner).json()
        self.assertEqual(updated["credentials"], 0)
        self.assertEqual(updated["projects"], 2)
        self.assertEqual(updated["notes"], 1)
        self.assertEqual(len(updated["recent"]), 1)
        self.assertEqual(updated["recent"][0]["project_id"], pid)
        self.assertEqual(
            self.client.get(url, headers=self.other).json()["credentials"], 1
        )

    def test_search_requires_explicit_synchronized_scope(self):
        _, pid, auth, _ = self.agent("Search")

        def search(**body):
            return self.client.post(self.discovery + "/search", headers=auth, json=body)

        for data in [
            dict(project_ids=[]),
            dict(project_ids=[pid] * 33),
            dict(project_ids=[pid], all_projects=True),
            dict(project_ids=[pid], mode="local"),
            dict(project_ids=[pid], workspace_id=str(uuid4())),
        ]:
            self.assertEqual(search(q="x", **data).status_code, 422)
        self.assertEqual(search(q="x", project_ids=[pid, pid]).status_code, 404)
        self.assertEqual(search(q="x", project_ids=[pid]).status_code, 409)
        url = self.projects + "/search"
        body = dict(q="test", project_ids=[pid])
        self.assertEqual(
            self.client.post(url, headers=auth, json=body).status_code, 401
        )
        self.assertEqual(
            self.client.post(url, headers=self.owner, json=body).status_code, 409
        )
        shared = self.shared()
        self.assertEqual(
            self.client.delete(
                self.projects + "/" + shared, headers=self.owner
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                url, headers=self.owner, json=dict(q="test", project_ids=[pid, shared])
            ).status_code,
            404,
        )

    def test_inflight_shared_write(self):
        from memora.api.dependencies import agents
        from memora.application.agent_memory import AgentMemory
        from memora.application.projects import ProjectNotFound
        from memora.domain.agents import AgentAction

        control, _, headers, _ = self.agent("Writer")
        pid = self.shared()
        self.grant(pid, control, "write", 0)

        async def exercise():
            actor = await agents.authenticate(headers["Authorization"].split()[1])
            memory = AgentMemory(agents, actor)
            workspace, _ = await agents.authorize(actor, pid, AgentAction.UPDATE)
            async with memory.scope(pid, AgentAction.UPDATE):
                revoke = asyncio.create_task(
                    agents.set_member(workspace, pid, actor.agent_id, "none", 1)
                )
                await asyncio.sleep(0)
                self.assertFalse(revoke.done())
            await asyncio.wait_for(revoke, 5)
            with self.assertRaises(ProjectNotFound):
                await memory.create(pid, "after.md", "blocked")

        self.client.portal.call(exercise)

    def test_shared_membership(self):
        a, private, auth, _ = self.agent("Alice")
        pid = self.shared()
        b, _, reader, _ = self.agent("Bob")
        c, _, foreign, _ = self.agent("Carol", self.other)
        project = f"{self.projects}/{pid}"
        base = f"{self.discovery}/{pid}"
        note = base + "/notes/same.md"
        self.grant(private, b, "read", 0, 404)
        self.grant(pid, c, "write", 0, 404)
        self.assertEqual(
            self.client.get(project + "/members", headers=self.other).status_code, 404
        )
        self.grant(pid, a, "write", 0)
        self.grant(pid, b, "read", 0, 409)
        default = next(
            p["id"]
            for p in self.client.get(self.projects, headers=self.owner).json()
            if p["is_default"]
        )
        for target in (pid, default):
            self.assertEqual(
                self.client.put(
                    f"{self.projects}/{target}/default", headers=self.owner
                ).status_code,
                200,
            )
        sha = self.write(pid, auth, "sharedtext")
        for headers in [reader, foreign]:
            self.assertEqual(self.client.get(note, headers=headers).status_code, 404)
            self.assertNotIn(pid, self.client.get(self.discovery, headers=headers).text)
        self.grant(pid, b, "read", 1)
        self.assertEqual(
            self.client.get(base + "/search?q=sharedtext", headers=reader).json()[0][
                "preview"
            ],
            "sharedtext",
        )
        self.assertEqual(
            self.client.get(self.discovery, headers=reader).json()[1]["access"], "read"
        )
        edit = dict(content="updated", expected_sha256=sha)
        self.assertEqual(
            self.client.put(note, headers=reader, json=edit).status_code, 404
        )
        self.assertEqual(
            self.client.delete(
                note + "?expected_sha256=" + sha, headers=auth
            ).status_code,
            404,
        )
        self.grant(pid, b, "write", 2)
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda h: self.client.put(note, headers=h, json=edit).status_code,
                    [reader, auth],
                )
            )
        self.assertEqual(sorted(results), [200, 409])
        self.grant(pid, b, "none", 3)
        for suffix in [
            "/notes",
            "/notes/same.md",
            "/search?q=sharedtext",
            "/graph",
            "/export?path=same.md",
            "/search?mode=indexed&q=sharedtext",
        ]:
            self.assertEqual(
                self.client.get(base + suffix, headers=reader).status_code, 404, suffix
            )
        self.assertNotIn(pid, self.client.get(self.discovery, headers=reader).text)
        self.assertEqual(
            self.client.delete(project, headers=self.owner).status_code, 200
        )
        self.assertEqual(
            self.client.post(project + "/restore", headers=self.owner).status_code, 200
        )
        self.assertEqual(self.client.get(note, headers=auth).status_code, 404)
        self.grant(pid, a, "delete", 5)
        sha = self.client.get(note, headers=auth).json()["sha256"]
        self.assertEqual(
            self.client.delete(
                note + "?expected_sha256=" + sha, headers=auth
            ).status_code,
            204,
        )

    def test_private_contents_and_denials_before_io(self):
        control, a, auth, _ = self.agent("Alpha")
        _, b, other, _ = self.agent("Beta")
        _, c, foreign, _ = self.agent("Alpha", self.other)
        personal = next(
            p["id"]
            for p in self.client.get(self.projects, headers=self.owner).json()
            if p["visibility"] == "user_private"
        )
        for pid, headers, text in [
            (a, auth, "AlphaOnly"),
            (b, other, "BetaOnly"),
            (c, foreign, "ForeignOnly"),
        ]:
            self.write(pid, headers, text)
            base = f"{self.discovery}/{pid}"
            self.assertEqual(
                [
                    p["id"]
                    for p in self.client.get(self.discovery, headers=headers).json()
                ],
                [pid],
            )
            self.assertEqual(
                self.client.get(base + "/notes/same.md", headers=headers).json()[
                    "content"
                ],
                text,
            )
            self.assertEqual(
                self.client.get(base + "/notes", headers=headers).json()[0]["preview"],
                text,
            )
            self.assertEqual(
                self.client.get(base + "/export?path=same.md", headers=headers).text,
                text,
            )
            self.assertEqual(
                self.client.get(base + "/search?q=Only", headers=headers).json()[0][
                    "preview"
                ],
                text,
            )
            self.assertEqual(
                self.client.get(base + "/graph", headers=headers).json()["nodes"][0][
                    "id"
                ],
                "same.md",
            )
        self.assertEqual(
            self.client.get(f"{self.discovery}/{a}/search?q=Beta", headers=auth).json(),
            [],
        )
        self.assertEqual(
            self.client.post(control + "/disable", headers=self.other).status_code, 404
        )
        from memora.api.dependencies import projects as project_service

        with (
            patch("memora.application.projects.ProjectService.project_root") as root,
            patch.object(
                project_service.engine.runtime, "ensure_ready", new_callable=AsyncMock
            ) as upstream,
        ):
            for pid in (b, c, personal, "not-a-uuid", str(uuid4())):
                if pid == c:
                    self.assertEqual(
                        self.client.post(
                            self.projects + "/search",
                            headers=self.owner,
                            json=dict(project_ids=[a, c], mode="hybrid", q="x"),
                        ).status_code,
                        404,
                    )
                for mode in ("indexed", "vector", "hybrid"):
                    response = self.client.post(
                        self.discovery + "/search",
                        headers=auth,
                        json=dict(project_ids=[a, pid], mode=mode, q="test"),
                    )
                    self.assertEqual(response.status_code, 404)
                base = f"{self.discovery}/{pid}"
                for path in (
                    "/notes",
                    "/notes/same.md",
                    "/graph",
                    "/search?q=test",
                    "/search?q=test&mode=indexed",
                    "/search?q=test&mode=vector",
                    "/search?q=test&mode=hybrid",
                    "/export?path=same.md",
                    "/attachments/file.pdf",
                ):
                    r = self.client.get(base + path, headers=auth)
                    self.assertEqual(
                        (r.status_code, r.json()),
                        (404, {"detail": "Project not found"}),
                    )
                self.assertEqual(
                    self.client.post(
                        base + "/notes?path=note.md",
                        headers=auth,
                        json={"content": "denied"},
                    ).status_code,
                    404,
                )
                self.assertEqual(
                    self.client.delete(
                        base + "/notes/same.md?expected_sha256=" + "0" * 64,
                        headers=auth,
                    ).status_code,
                    404,
                )
            root.assert_not_called()
            upstream.assert_not_called()
        for path in (
            self.management,
            self.projects,
            "/api/memory/search",
            "/api/me",
            f"{self.projects}/{b}/memory/search",
        ):
            self.assertEqual(self.client.get(path, headers=auth).status_code, 401, path)
        self.assertEqual(
            self.client.get(self.discovery, headers=self.owner).status_code, 401
        )
        self.assertEqual(
            self.client.get(
                self.discovery + "?all_projects=true", headers=auth
            ).status_code,
            422,
        )
        base = f"{self.discovery}/{a}"
        for path in ("../same.md", f"memory://{b}/same.md", "/tmp/a.md", "..\\same.md"):
            self.assertEqual(
                self.client.post(
                    base + "/notes",
                    headers=auth,
                    params={"path": path},
                    json={"content": "bad"},
                ).status_code,
                422,
            )
        self.assertEqual(
            self.client.post(
                base + "/notes?path=test.md",
                headers=auth,
                json={"content": "test", "agent_id": b},
            ).status_code,
            422,
        )
        root = project_directory(a)
        sibling = project_directory(b)
        (root / "example.pdf").write_bytes(b"private")
        self.assertEqual(
            self.client.get(base + "/attachments/example.pdf", headers=auth).content,
            b"private",
        )
        escape = "escape.md"
        try:
            (root / escape).symlink_to(sibling / "same.md")
            self.addCleanup((root / escape).unlink)
        except OSError as error:
            if os.name != "nt" or error.winerror != 1314:
                raise
            # Windows without symlink privileges can still create a real
            # directory junction pointing at the other Agent's same.md.
            import _winapi

            link = root / "escape"
            _winapi.CreateJunction(str(sibling), str(link))
            self.addCleanup(link.rmdir)
            self.assertTrue(link.is_junction())
            escape = "escape/same.md"
        self.assertEqual((root / escape).resolve(), (sibling / "same.md").resolve())
        self.assertEqual(
            self.client.get(base + "/notes/" + escape, headers=auth).status_code, 422
        )
        self.assertNotIn(
            "BetaOnly", self.client.get(base + "/notes", headers=auth).text
        )

    def test_creation_rollback_and_retry(self):
        data = {"name": "Transactional", "request_id": str(uuid4())}
        before = set((_root / "users").glob("*/project/*"))
        with closing(sqlite3.connect(_root / "platform.db")) as db, db:
            db.execute("""CREATE TRIGGER abort_private BEFORE INSERT ON project
            WHEN NEW.visibility='agent_private' BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
            try:
                self.assertEqual(
                    self.client.post(
                        self.management, headers=self.owner, json=data
                    ).status_code,
                    409,
                )
                self.assertEqual(
                    self.client.get(self.management, headers=self.owner).json(), []
                )
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM agent WHERE name='Transactional'"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(set((_root / "users").glob("*/project/*")), before)
            finally:
                db.execute("DROP TRIGGER abort_private")
        from memora.api.dependencies import projects as project_service

        with patch.object(
            project_service.engine.registry,
            "publish_projects",
            side_effect=OSError,
        ):
            created = self.client.post(self.management, headers=self.owner, json=data)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(
            self.client.post(self.management, headers=self.owner, json=data).json(),
            created.json(),
        )
        self.assertEqual(
            self.client.post(
                self.management, headers=self.owner, json={**data, "name": "Other"}
            ).status_code,
            409,
        )
        self.assertEqual(
            len(self.client.get(self.management, headers=self.owner).json()), 1
        )

    def test_revocation_expiry_and_management_boundaries(self):
        control, pid, auth, key = self.agent("Alpha")
        second, _, _, _ = self.agent("Beta")
        url = control + "/credentials"
        self.assertEqual(
            self.client.delete(
                second + "/credentials/" + key, headers=self.owner
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                url + "/" + key + "/rotate",
                headers=self.owner,
                json={"expires_at": "2020-01-01T00:00:00Z"},
            ).status_code,
            409,
        )
        self.assertEqual(self.client.get(self.discovery, headers=auth).status_code, 200)
        for method, path in (
            ("POST", control + "/disable"),
            ("POST", url),
            ("DELETE", self.projects + "/" + pid),
            ("PUT", self.projects + "/" + pid + "/default"),
            ("POST", self.management),
        ):
            self.assertEqual(
                self.client.request(method, path, headers=auth).status_code, 401
            )
        self.assertEqual(
            self.client.get(
                f"{self.discovery}/{pid}/search?q=test&mode=indexed", headers=auth
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(control + "/disable", headers=self.owner).status_code, 200
        )
        with patch("memora.application.projects.ProjectService.project_root") as root:
            self.assertEqual(
                self.client.get(
                    f"{self.discovery}/{pid}/notes", headers=auth
                ).status_code,
                401,
            )
            root.assert_not_called()
        folder = project_directory(pid)
        folder.rmdir()
        self.assertEqual(
            self.client.post(control + "/enable", headers=self.owner).status_code, 409
        )

    def test_lifecycle_rotation_and_conflicts(self):
        control, pid, auth, key = self.agent("Alpha")
        _, b, _, _ = self.agent("Beta")
        url = control + "/credentials"
        note = f"{self.discovery}/{pid}/notes/same.md"
        project = f"{self.projects}/{pid}"
        sha = self.write(pid, auth, "preserve")
        self.assertEqual(
            self.client.put(
                f"{self.projects}/{b}/default", headers=self.owner
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(self.discovery, headers=auth).json()[0]["id"], pid
        )
        self.assertEqual(
            self.client.delete(project, headers=self.owner).status_code, 409
        )
        result = self.client.post(
            url + "/" + key + "/rotate", headers=self.owner
        ).json()
        self.assertEqual(self.client.get(note, headers=auth).status_code, 401)
        fresh = {"Authorization": "Bearer " + result["token"]}
        self.assertEqual(
            self.client.get(note, headers=fresh).json()["content"], "preserve"
        )
        self.assertNotIn(
            result["token"], self.client.get(self.management, headers=self.owner).text
        )
        self.assertEqual(
            self.client.delete(
                url + "/" + result["credential_id"], headers=self.owner
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get(note, headers=fresh).status_code, 401)
        tokens = [
            self.client.post(url, headers=self.owner).json()["token"] for _ in range(2)
        ]
        self.assertEqual(
            self.client.post(control + "/disable", headers=self.owner).status_code, 200
        )
        self.assertEqual(
            self.client.delete(project, headers=self.owner).status_code, 200
        )
        self.assertEqual(
            self.client.post(control + "/enable", headers=self.owner).status_code, 409
        )
        self.assertEqual(
            self.client.post(project + "/restore", headers=self.owner).json()["id"], pid
        )
        self.assertEqual(
            self.client.get(project + "/notes/same.md", headers=self.owner).json()[
                "content"
            ],
            "preserve",
        )
        self.assertEqual(
            self.client.post(control + "/enable", headers=self.owner).status_code, 200
        )
        for token in tokens:
            self.assertEqual(
                self.client.get(
                    note, headers={"Authorization": "Bearer " + token}
                ).status_code,
                401,
            )
        new = self.client.post(url, headers=self.owner).json()
        auth = {"Authorization": "Bearer " + new["token"]}
        updated = self.client.put(
            note, headers=auth, json={"content": "edited", "expected_sha256": sha}
        ).json()
        self.assertEqual(
            self.client.delete(
                note + "?expected_sha256=" + sha, headers=auth
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.delete(
                note + "?expected_sha256=" + updated["sha256"], headers=auth
            ).status_code,
            204,
        )
        self.assertEqual(self.client.get(note, headers=auth).status_code, 404)
        with closing(sqlite3.connect(_root / "platform.db")) as db, db:
            self.assertNotIn(new["token"], " ".join(db.iterdump()))
            db.execute(
                "UPDATE agent_credential SET expires_at='2020-01-01 00:00:00' WHERE id=?",
                (new["credential_id"].replace("-", ""),),
            )
            self.assertGreater(
                db.execute(
                    "SELECT COUNT(*) FROM audit_event WHERE action='delete' AND result='success'"
                ).fetchone()[0],
                0,
            )
        self.assertEqual(self.client.get(self.discovery, headers=auth).status_code, 401)

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_RUNTIME_ROOT"),
        "Requires a temporary Basic Memory installation",
    )
    def test_live_indexed_search(self):
        control, a, auth, _ = self.agent("Alpha")
        _, b, second, _ = self.agent("Beta")
        self.write(
            a,
            auth,
            "# Alpha\n\norchidonly. A veterinarian treats sick dogs and cats at the animal hospital.",
        )
        self.write(
            b,
            second,
            "# Beta\n\nvioletonly. A veterinarian treats sick dogs and cats at the animal hospital.",
        )
        shared = self.shared()
        self.grant(shared, control, "write", 0)
        self.write(
            shared,
            auth,
            "# Shared\n\nteamonly. A veterinarian treats sick dogs and cats at the animal hospital.",
        )
        # Seed the real model into this test Workspace for offline acceptance.
        cache = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]) / "fastembed_cache"
        if cache.is_dir():
            import shutil

            with closing(sqlite3.connect(_root / "platform.db")) as db, db:
                home = db.execute(
                    "SELECT w.data_dir FROM workspace w JOIN project p ON p.workspace_id=w.id WHERE p.id=?",
                    (a.replace("-", ""),),
                ).fetchone()[0]
            shutil.copytree(
                cache, Path(home) / "config" / "fastembed_cache", dirs_exist_ok=True
            )
        runtime = _root / "basic-memory-runtime"
        target = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve() / (
            "basic-memory-runtime"
        )
        try:
            runtime.symlink_to(target, target_is_directory=True)
        except OSError:
            # Unprivileged Windows accounts cannot create symlinks; a junction
            # provides the same visibility for the engine start directory.
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(runtime), str(target)],
                check=True,
                capture_output=True,
            )
            self.addCleanup(lambda: os.path.islink(runtime) or runtime.unlink())
        else:
            self.addCleanup(runtime.unlink)
        sync = self.client.post(self.projects + "/sync", headers=self.owner)
        self.assertEqual(sync.json(), {"synced": True})
        with closing(sqlite3.connect(_root / "platform.db")) as db, db:
            external = db.execute(
                "SELECT memory_project_id FROM project WHERE id=?",
                (a.replace("-", ""),),
            ).fetchone()[0]
        self.assertTrue(external)
        self.assertEqual(
            self.client.get(
                f"{self.discovery}/{external}/notes", headers=auth
            ).status_code,
            404,
        )
        for pid, headers, own, other in (
            (shared, auth, "teamonly", "orchidonly"),
            (a, auth, "orchidonly", "violetonly"),
            (b, second, "violetonly", "orchidonly"),
        ):
            url = f"{self.discovery}/{pid}/search?mode=indexed&q="
            for _ in range(30):
                result = self.client.get(url + own, headers=headers)
                self.assertEqual(result.status_code, 200, result.text)
                if result.json():
                    break
                time.sleep(0.5)
            self.assertIn(own, result.text)
            self.assertEqual(self.client.get(url + other, headers=headers).json(), [])

        def combined(mode, q):
            return self.client.post(
                self.discovery + "/search",
                headers=auth,
                json=dict(project_ids=[a, shared], q=q, mode=mode),
            )

        for mode in ("indexed", "vector", "hybrid"):
            query = "veterinarian" if mode == "indexed" else "veterinary care for pets"
            for _ in range(30):
                hits = combined(mode, query)
                self.assertEqual(hits.status_code, 200, (mode, hits.text))
                if len(hits.json()) == 2:
                    break
                time.sleep(0.5)
            self.assertEqual(
                {r["project_id"] for r in hits.json()}, {a, shared}, (mode, hits.text)
            )
            self.assertNotIn("violetonly", hits.text)
            self.assertEqual(hits.headers["cache-control"], "no-store")
            individual = self.client.get(
                f"{self.discovery}/{shared}/search",
                params=dict(mode=mode, q=query),
                headers=auth,
            )
            self.assertIn("teamonly", individual.text)
            owner_hits = self.client.post(
                self.projects + "/search",
                headers=self.owner,
                json=dict(project_ids=[a, shared], mode=mode, q=query),
            )
            self.assertEqual(owner_hits.status_code, 200, owner_hits.text)
            self.assertEqual(owner_hits.headers["cache-control"], "no-store")
            self.assertEqual({h["project_id"] for h in owner_hits.json()}, {a, shared})
            self.assertNotIn("violetonly", owner_hits.text)
        mcp = self.client.post(
            "/mcp/agent",
            headers={
                **auth,
                "Host": "127.0.0.1:8000",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "search_projects",
                    "arguments": {
                        "project_ids": [a, shared],
                        "mode": "vector",
                        "q": "veterinary care for pets",
                    },
                },
            },
        )
        self.assertEqual(mcp.status_code, 200, mcp.text)
        self.assertEqual(
            {
                row["project_id"]
                for row in mcp.json()["result"]["structuredContent"]["result"]
            },
            {a, shared},
        )
        self.grant(shared, control, "none", 1)
        self.assertEqual(combined("vector", "pets").status_code, 404)
        self.assertEqual(
            self.client.get(
                f"{self.discovery}/{shared}/search?mode=indexed&q=teamonly",
                headers=auth,
            ).status_code,
            404,
        )


class StreamableMCPTests(unittest.IsolatedAsyncioTestCase):
    """Use the actual SDK over TCP with the module's migrated temporary database."""

    async def test_private_tools(self):
        import socket
        from contextlib import AsyncExitStack

        import httpx
        import uvicorn
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with AsyncExitStack() as stack:
            stack.enter_context(
                patch.dict(
                    os.environ, {"MEMORA_MCP_ORIGIN": "https://memory.example.com"}
                )
            )
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            base = f"http://127.0.0.1:{listener.getsockname()[1]}"
            server = uvicorn.Server(
                uvicorn.Config(app, log_config=None, access_log=False, ws="none")
            )
            task = asyncio.create_task(server.serve(sockets=[listener]))

            async def shutdown():
                server.should_exit = True
                await asyncio.wait_for(task, timeout=15)

            stack.push_async_callback(shutdown)
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        await task
                        self.fail("HTTP server failed to start")
                    await asyncio.sleep(0.01)
            http = await stack.enter_async_context(
                httpx.AsyncClient(base_url=base, trust_env=False)
            )

            async def register():
                result = await http.post(
                    "/api/register",
                    json={
                        "email": f"{uuid4()}@example.com",
                        "password": "mcp-integration",
                    },
                )
                return {"Authorization": "Bearer " + result.json()["access_token"]}

            owner = await register()

            async def connect(name, headers):
                created = await http.post(
                    "/api/workspace/agents",
                    headers=headers,
                    json={"name": name, "request_id": str(uuid4())},
                )
                control = "/api/workspace/agents/" + created.json()["id"]
                issued = await http.post(control + "/credentials", headers=headers)
                bearer = {"Authorization": "Bearer " + issued.json()["token"]}
                client = await stack.enter_async_context(
                    httpx.AsyncClient(headers=bearer, trust_env=False)
                )
                read, write, _ = await stack.enter_async_context(
                    streamable_http_client(base + "/mcp/agent", http_client=client)
                )
                session = await stack.enter_async_context(ClientSession(read, write))
                initialized = await session.initialize()
                self.assertEqual(initialized.serverInfo.name, "memora")
                projects = await session.call_tool("list_projects", {})
                self.assertFalse(projects.isError)
                self.assertEqual(
                    [p["id"] for p in projects.structuredContent["result"]],
                    [created.json()["project_id"]],
                )
                return (
                    session,
                    created.json()["project_id"],
                    control,
                    bearer,
                    issued.json()["credential_id"],
                )

            a, pid, control, bearer, key = await connect("A", owner)
            b, bid, _, _, _ = await connect("B", owner)
            _, foreign, _, _, _ = await connect("A", await register())
            shared = (
                await http.post(
                    "/api/workspace/projects",
                    headers=owner,
                    json={"name": "Team", "shared": True},
                )
            ).json()["id"]
            member_url = (
                f"/api/workspace/projects/{shared}/members/" + control.split("/")[-1]
            )
            for version, access in enumerate(["write", "read", "none"]):
                response = await http.put(
                    member_url, headers=owner, json=dict(version=version, access=access)
                )
                self.assertEqual(response.status_code, 204)
                listing = await a.call_tool("list_projects", {})
                self.assertEqual(
                    shared in [p["id"] for p in listing.structuredContent["result"]],
                    access != "none",
                )
                shared_args = {
                    "project_id": shared,
                    "path": access + ".md",
                    "content": "team",
                }
                self.assertEqual(
                    (await a.call_tool("create_note", shared_args)).isError,
                    access != "write",
                )
                self.assertTrue(
                    (await b.call_tool("list_notes", {"project_id": shared})).isError
                )
            tools = (await a.list_tools()).tools
            self.assertEqual(
                {t.name for t in tools},
                {
                    "list_projects",
                    "list_notes",
                    "read_note",
                    "search_notes",
                    "search_projects",
                    "create_note",
                    "update_note",
                    "delete_note",
                    "get_graph",
                },
            )
            self.assertTrue(
                all(t.inputSchema["additionalProperties"] is False for t in tools)
            )
            args = {"project_id": pid, "path": "same.md"}
            other = {**args, "project_id": bid}
            writes = await asyncio.gather(
                a.call_tool("create_note", {**args, "content": "orchid"}),
                b.call_tool("create_note", {**other, "content": "violet"}),
            )
            self.assertFalse(any(w.isError for w in writes))
            for session, options, expected in [
                (a, args, "orchid"),
                (b, other, "violet"),
            ]:
                read = await session.call_tool("read_note", options)
                self.assertEqual(read.structuredContent["result"]["content"], expected)
                listed = await session.call_tool(
                    "list_notes", {"project_id": options["project_id"]}
                )
                self.assertEqual(
                    listed.structuredContent["result"][0]["preview"], expected
                )
            found = await a.call_tool(
                "search_notes", {"project_id": pid, "q": "violet"}
            )
            self.assertEqual(found.structuredContent["result"], [])
            graph = await b.call_tool("get_graph", {"project_id": bid})
            self.assertEqual(
                graph.structuredContent["result"]["nodes"][0]["path"], "same.md"
            )
            personal = next(
                p["id"]
                for p in (
                    await http.get("/api/workspace/projects", headers=owner)
                ).json()
                if p["visibility"] == "user_private"
            )
            from memora.api.dependencies import projects as project_service

            with (
                patch(
                    "memora.application.projects.ProjectService.project_root"
                ) as root,
                patch.object(
                    project_service.engine.runtime,
                    "ensure_ready",
                    new_callable=AsyncMock,
                ) as runtime,
                patch.object(
                    project_service.engine.search,
                    "search",
                    new_callable=AsyncMock,
                ) as runtime_search,
            ):
                for denied in [bid, foreign, personal, "invalid"]:
                    mixed = await a.call_tool(
                        "search_projects",
                        dict(project_ids=[pid, denied], mode="hybrid", q="x"),
                    )
                    self.assertTrue(mixed.isError)
                    for tool, params in [
                        ("read_note", {"path": "same.md"}),
                        ("search_notes", {"q": "x", "mode": "indexed"}),
                        ("create_note", {"path": "x.md", "content": "no"}),
                    ]:
                        denied_result = await a.call_tool(
                            tool, {"project_id": denied, **params}
                        )
                        self.assertTrue(denied_result.isError)
                        self.assertEqual(
                            denied_result.content[0].text, "404 Project not found"
                        )
                root.assert_not_called()
                runtime.assert_not_called()
                runtime_search.assert_not_called()
            for name, params in [
                ("list_projects", {"workspace_id": pid}),
                ("read_note", {"path": "same.md"}),
                ("read_note", {**args, "path": "../same.md"}),
                ("search_notes", {"q": "xx", "project_id": pid, "all_projects": True}),
                ("delete_project", {"project_id": pid}),
                ("update_note", {**args, "content": "no"}),
            ]:
                self.assertTrue((await a.call_tool(name, params)).isError)
            sha = writes[0].structuredContent["result"]["sha256"]
            result = await a.call_tool(
                "update_note", {**args, "content": "new", "expected_sha256": sha}
            )
            self.assertFalse(result.isError)
            self.assertTrue(
                (
                    await a.call_tool("delete_note", {**args, "expected_sha256": sha})
                ).isError
            )
            self.assertFalse(
                (
                    await a.call_tool(
                        "delete_note",
                        {
                            **args,
                            "expected_sha256": result.structuredContent["result"][
                                "sha256"
                            ],
                        },
                    )
                ).isError
            )

            async def rpc(headers):
                return await http.post(
                    "/mcp/agent",
                    headers={
                        **headers,
                        "Accept": "application/json, text/event-stream",
                    },
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )

            for headers in [{}, owner]:
                self.assertEqual((await rpc(headers)).status_code, 401)
            self.assertEqual(
                (
                    await rpc({**bearer, "Origin": "https://invalid.example"})
                ).status_code,
                403,
            )
            self.assertEqual(
                (await rpc({**bearer, "Host": "invalid.example"})).status_code, 421
            )
            self.assertEqual((await rpc(bearer)).headers["cache-control"], "no-store")
            public = await rpc(
                {
                    **bearer,
                    "Host": "memory.example.com",
                    "Origin": "https://memory.example.com",
                }
            )
            self.assertEqual(public.status_code, 200)
            rotated = await http.post(
                f"{control}/credentials/{key}/rotate", headers=owner
            )
            self.assertEqual((await rpc(bearer)).status_code, 401)
            fresh = {"Authorization": "Bearer " + rotated.json()["token"]}
            self.assertEqual((await rpc(fresh)).status_code, 200)
            await http.post(control + "/disable", headers=owner)
            self.assertEqual((await rpc(fresh)).status_code, 401)


class StartupResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_auto_sync_is_opt_in_only(self) -> None:
        import importlib
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        app_module = importlib.import_module("memora.app")
        fake_projects = SimpleNamespace(
            prepare_engine=AsyncMock(),
            recover=AsyncMock(),
            report_unmanaged=AsyncMock(),
        )
        calls: list[bool] = []

        class FakeIndex:
            def __init__(self, *_args):
                self.close = AsyncMock()

        class FakeInstall:
            def __init__(self, *_args, **_kwargs):
                self.recover = AsyncMock()
                self.close = AsyncMock()

            async def ensure_pinned_engine(self):
                calls.append(True)
                return None

        class FakeUpdate:
            def __init__(self, *_args):
                self.recover = AsyncMock()
                self.close = AsyncMock()

        class FakeManager:
            @asynccontextmanager
            async def run(self):
                yield

        fake_engine = SimpleNamespace(dispose=AsyncMock())
        resolved_root = await asyncio.to_thread(lambda: _root.resolve())
        for value, expected in (("", 0), ("1", 1), ("false", 0)):
            calls.clear()
            with (
                patch.dict(
                    os.environ,
                    {
                        "MEMORA_AUTO_SYNC_ENGINE": value,
                        "BMP_AUTO_SYNC_ENGINE": "",
                    },
                ),
                patch.object(app_module, "DATA_ROOT", resolved_root),
                patch.object(app_module, "assert_database_current", new=AsyncMock()),
                patch("memora.api.dependencies.projects", fake_projects),
                patch("memora.application.indexing.IndexService", FakeIndex),
                patch(
                    "memora.application.installations.InstallationService",
                    FakeInstall,
                ),
                patch("memora.application.updates.UpdateService", FakeUpdate),
                patch("memora.manager.stop_workspace_apis", new=AsyncMock()),
                patch.object(
                    app_module.agent_mcp, "manager", return_value=FakeManager()
                ),
                patch("memora.infrastructure.db.session.engine", fake_engine),
            ):
                async with app_module.lifespan(
                    SimpleNamespace(state=SimpleNamespace())
                ):
                    pass
            self.assertEqual(len(calls), expected, value)

    async def test_missing_project_directory_does_not_block_management_startup(
        self,
    ) -> None:
        import importlib
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from memora.application.projects import (
            ProjectRegistryUnavailable,
            ProjectStorageMissing,
        )

        app_module = importlib.import_module("memora.app")
        fake_projects = SimpleNamespace(
            prepare_engine=AsyncMock(side_effect=ProjectStorageMissing()),
            recover=AsyncMock(side_effect=ProjectRegistryUnavailable()),
            report_unmanaged=AsyncMock(),
        )

        class FakeIndex:
            def __init__(self, *_args):
                self.close = AsyncMock()

        class FakeInstall:
            def __init__(self, *_args, **_kwargs):
                self.recover = AsyncMock()
                self.close = AsyncMock()

        class FakeUpdate:
            def __init__(self, *_args):
                self.recover = AsyncMock()
                self.close = AsyncMock()

        entered = []

        class FakeManager:
            @asynccontextmanager
            async def run(self):
                entered.append(True)
                yield

        manager = FakeManager()
        stop = AsyncMock()
        fake_engine = SimpleNamespace(dispose=AsyncMock())
        application = SimpleNamespace(state=SimpleNamespace())
        resolved_root = await asyncio.to_thread(lambda: _root.resolve())
        with (
            patch.object(app_module, "DATA_ROOT", resolved_root),
            patch.object(app_module, "assert_database_current", new=AsyncMock()),
            patch("memora.api.dependencies.projects", fake_projects),
            patch("memora.application.indexing.IndexService", FakeIndex),
            patch("memora.application.installations.InstallationService", FakeInstall),
            patch("memora.application.updates.UpdateService", FakeUpdate),
            patch("memora.manager.stop_workspace_apis", stop),
            patch.object(app_module.agent_mcp, "manager", return_value=manager),
            patch("memora.infrastructure.db.session.engine", fake_engine),
            self.assertLogs("memora.app", level="WARNING") as logs,
        ):
            async with app_module.lifespan(application):
                self.assertTrue(entered)
                self.assertIsInstance(application.state.indexing, FakeIndex)
                self.assertIsInstance(application.state.installations, FakeInstall)
                self.assertIsInstance(application.state.updates, FakeUpdate)
        fake_projects.prepare_engine.assert_awaited_once()
        fake_projects.recover.assert_awaited_once()
        fake_projects.report_unmanaged.assert_awaited_once()
        self.assertTrue(
            any("prepare_engine" in line and "未完成" in line for line in logs.output)
        )
        self.assertTrue(
            any("recover" in line and "未完成" in line for line in logs.output)
        )
        application.state.indexing.close.assert_awaited_once()
        application.state.installations.close.assert_awaited_once()
        application.state.updates.close.assert_awaited_once()
        stop.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
