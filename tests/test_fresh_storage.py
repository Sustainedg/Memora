"""Fresh-install storage fixture and target-layout checks.

The fixture uses only a new temporary root, an empty SQLite platform database
and synthetic content. It is intentionally expected to expose missing target
layout behaviour until the staged implementation reaches the corresponding
steps.
"""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

PASSWORD = "synthetic-passphrase-12345"
PROJECTS = "/api/workspace/projects"


def _credentials(email: str) -> dict[str, str]:
    return {"email": email, "password": PASSWORD}


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text("utf-8"))


def _db_id(value: str) -> str:
    return UUID(str(value)).hex


def _project_root(root: Path, project_id: str) -> Path:
    with closing(sqlite3.connect(root / "platform.db")) as database:
        row = database.execute(
            "SELECT root_path FROM project WHERE id = ?", (_db_id(project_id),)
        ).fetchone()
    if row is None:
        raise AssertionError(f"Missing project row: {project_id}")
    return Path(row[0])


def _resolved(value: str | Path) -> Path:
    return Path(value).resolve()


def _fresh_settings() -> object:
    from memora.application.initialization import InitialSettings

    return InitialSettings(
        email="admin@example.org",
        password=PASSWORD,
        model="zh",
        rerank=False,
    )


class FreshInitializationTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_initialization_uses_target_layout(self) -> None:
        from memora.application.initialization import initialize

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            await initialize(root, _fresh_settings())
            deployment = _read_json(root / "deployment.json")
            admin_id = str(deployment["admin_id"])
            home = root / "users" / admin_id
            project_root = (home / "project" / "个人知识库").resolve()

            with closing(sqlite3.connect(root / "platform.db")) as database:
                columns = {
                    row[1]
                    for row in database.execute("PRAGMA table_info(project)").fetchall()
                }
                self.assertIn("directory_name", columns)
                self.assertIn("directory_key", columns)
                rows = database.execute(
                    "SELECT id, name, memory_project_name, root_path, "
                    "directory_name, directory_key, is_default, state "
                    "FROM project"
                ).fetchall()

            self.assertEqual(len(rows), 1)
            (
                project_id,
                name,
                memory_name,
                stored_root,
                directory_name,
                key,
                is_default,
                state,
            ) = rows[0]
            self.assertEqual(project_id, rows[0][0])
            self.assertTrue(is_default)
            self.assertEqual(name, "个人知识库")
            self.assertEqual(memory_name, "main")
            self.assertEqual(_resolved(stored_root), project_root)
            self.assertEqual(directory_name, "个人知识库")
            self.assertEqual(
                key,
                unicodedata.normalize(
                    "NFC",
                    unicodedata.normalize("NFC", directory_name).casefold(),
                ),
            )
            self.assertEqual(state, "active")
            self.assertTrue(project_root.is_dir())
            self.assertEqual(
                {item.name for item in home.iterdir()}, {"config", "project"}
            )
            self.assertFalse((home / "notes").exists())
            self.assertFalse((home / "projects").exists())

            config_path = home / "config" / "basic-memory" / "config.json"
            self.assertTrue(config_path.is_file())
            self.assertFalse((home / "config" / "config.json").exists())
            config = _read_json(config_path)
            entries = config["projects"]
            self.assertEqual(_resolved(entries["main"]["path"]), project_root)

            shared_config = root / "shared-engine" / "config" / "config.json"
            self.assertTrue(shared_config.is_file())
            shared_entries = _read_json(shared_config)["projects"]
            self.assertEqual(
                _resolved(shared_entries["main"]["path"]),
                _resolved(root / "shared-engine" / "notes"),
            )

    async def test_interrupted_publication_and_restart_keep_single_layout(self) -> None:
        from memora.application.initialization import initialize
        from memora.infrastructure.db.initialization import (
            OccupiedDatabase,
            recover_publication,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            await initialize(root, _fresh_settings())
            deployment = root / "deployment.json"
            saved = _read_json(deployment)
            admin_id = str(saved["admin_id"])

            pending = root / "deployment.pending"
            deployment.replace(pending)
            self.assertTrue(await recover_publication(root))
            self.assertTrue(deployment.is_file())
            self.assertFalse(pending.exists())

            with self.assertRaises(OccupiedDatabase):
                await initialize(root, _fresh_settings())

            with closing(sqlite3.connect(root / "platform.db")) as database:
                self.assertEqual(
                    database.execute("SELECT count(*) FROM user_account").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    database.execute("SELECT count(*) FROM project").fetchone()[0],
                    1,
                )
                row = database.execute("SELECT root_path FROM project").fetchone()
            self.assertEqual(
                _resolved(row[0]),
                _resolved(root / "users" / admin_id / "project" / "个人知识库"),
            )

    async def test_interrupted_first_start_without_commit_is_discarded(self) -> None:
        from memora.application.initialization import initialize
        from memora.infrastructure.db.initialization import recover_publication
        from memora.infrastructure.deployment import (
            PendingInstallation,
            private_write,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = PendingInstallation(
                secret="s" * 48, database_url=None, admin_id=str(uuid4())
            )
            pending = root / "deployment.pending"
            await asyncio.to_thread(private_write, pending, record.model_dump_json())

            # Nothing was committed, so the record is dropped and the
            # installation starts from scratch.
            self.assertFalse(await recover_publication(root))
            self.assertFalse(pending.exists())

            await initialize(root, _fresh_settings())
            self.assertTrue((root / "deployment.json").is_file())
            with closing(sqlite3.connect(root / "platform.db")) as database:
                self.assertEqual(
                    database.execute("SELECT count(*) FROM user_account").fetchone()[0],
                    1,
                )

    async def test_interrupted_first_start_after_commit_is_finished(self) -> None:
        from memora.application.initialization import initialize
        from memora.infrastructure.db.initialization import recover_publication

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            await initialize(root, _fresh_settings())
            deployment = root / "deployment.json"
            saved = _read_json(deployment)
            admin_id = str(saved["admin_id"])
            home = root / "users" / admin_id
            config_file = home / "config" / "basic-memory" / "config.json"
            project_root = home / "project" / "个人知识库"

            # The rows were committed but the files were never published.
            config_file.unlink()
            project_root.rmdir()
            deployment.replace(root / "deployment.pending")

            self.assertTrue(await recover_publication(root))
            self.assertTrue(deployment.is_file())
            self.assertFalse((root / "deployment.pending").exists())
            self.assertTrue(config_file.is_file())
            self.assertTrue(project_root.is_dir())
            self.assertEqual(
                _resolved(_read_json(config_file)["projects"]["main"]["path"]),
                _resolved(project_root),
            )

    async def test_failed_connect_does_not_lock_the_next_attempt(self) -> None:
        """A connection that never opened must not block a corrected retry."""
        from memora.application.initialization import InitialSettings, initialize
        from memora.infrastructure.db.initialization import OccupiedDatabase

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            unreachable = InitialSettings(
                email="admin@example.org",
                password=PASSWORD,
                postgres={
                    "host": "127.0.0.1",
                    "port": 1,
                    "database": "missing",
                    "username": "nobody",
                    "pass" + "word": "secret",
                },
                model="zh",
                rerank=False,
            )
            # The driver raises a connection error; its exact type is
            # version-specific, so the record cleanup is what matters here.
            with self.assertRaises(Exception):  # noqa: B017
                await initialize(root, unreachable)
            # Nothing was committed, so no record may survive the failure.
            self.assertFalse((root / "deployment.pending").exists())
            self.assertFalse((root / "deployment.json").exists())

            await initialize(root, _fresh_settings())
            self.assertTrue((root / "deployment.json").is_file())
            with closing(sqlite3.connect(root / "platform.db")) as database:
                self.assertEqual(
                    database.execute("SELECT count(*) FROM user_account").fetchone()[0],
                    1,
                )
            with self.assertRaises(OccupiedDatabase):
                await initialize(root, _fresh_settings())


class FreshStorageScenarioTests(unittest.TestCase):
    def test_two_user_fixture_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_DATA_DIR=str(root),
                MEMORA_DATABASE_URL=(
                    f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}"
                ),
                MEMORA_SECRET_KEY="synthetic-fixture-secret-0123456789abcdef",
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            for phase in ("seed", "verify"):
                subprocess.run(
                    [sys.executable, __file__, phase, str(root)],
                    env=env,
                    check=True,
                    timeout=300,
                )

            state = _read_json(root / "fixture.json")
            self._assert_target_layout(root, state)
            verify = state["verify"]
            self.assertTrue(verify["alice_marker"])
            self.assertTrue(verify["bob_marker"])
            self.assertTrue(verify["default_switched"])
            self.assertFalse(verify["runtime_offline_sync"])
            self.assertEqual(verify["runtime_offline_proxy"], 503)
            self.assertEqual(verify["cross_user_read"], 404)
            self.assertEqual(verify["bad_path"], 422)
            self.assertFalse(verify["missing_directory_recreated"])
            self.assertTrue(verify["missing_directory_error"])
            self.assertEqual(verify["agent_shared_read"], 200)
            self.assertEqual(verify["agent_revoked_read"], 404)
            self.assertTrue(verify["history_restored"])

    def _assert_target_layout(self, root: Path, state: dict[str, object]) -> None:
        with closing(sqlite3.connect(root / "platform.db")) as database:
            columns = {
                row[1]
                for row in database.execute("PRAGMA table_info(project)").fetchall()
            }
            if "directory_name" not in columns or "directory_key" not in columns:
                self.fail("project table lacks directory_name/directory_key")
            rows = database.execute(
                "SELECT p.id, p.name, p.memory_project_name, p.root_path, "
                "p.directory_name, p.directory_key, p.state, w.owner_id "
                "FROM project p JOIN workspace w ON w.id = p.workspace_id"
            ).fetchall()

        self.assertTrue(rows)
        owner_directories: dict[str, set[str]] = {}
        project_by_id: dict[str, sqlite3.Row | tuple[object, ...]] = {}
        for (
            project_id,
            name,
            memory_name,
            stored_root,
            directory_name,
            directory_key,
            project_state,
            owner_id,
        ) in rows:
            project_by_id[_db_id(project_id)] = (
                name,
                memory_name,
                stored_root,
                directory_name,
                directory_key,
                project_state,
                owner_id,
            )
            home = root / "users" / str(UUID(owner_id))
            target = (home / "project" / directory_name).resolve()
            self.assertEqual(directory_name, name)
            self.assertTrue(directory_name)
            self.assertEqual(
                directory_key,
                unicodedata.normalize(
                    "NFC",
                    unicodedata.normalize("NFC", directory_name).casefold(),
                ),
            )
            self.assertEqual(Path(stored_root).resolve(), target)
            self.assertTrue(target.is_dir(), f"Missing project directory: {target}")
            owner_directories.setdefault(owner_id, set()).add(directory_name)

        for owner_id in (state["alice"]["id"], state["bob"]["id"]):
            home = root / "users" / owner_id
            self.assertEqual(
                {item.name for item in home.iterdir()}, {"config", "project"}
            )
            self.assertEqual(
                {item.name for item in (home / "project").iterdir()},
                owner_directories[_db_id(owner_id)],
            )
            self.assertFalse((home / "notes").exists())
            self.assertFalse((home / "projects").exists())
            self.assertTrue(
                (home / "config" / "basic-memory" / "config.json").is_file()
            )
            self.assertFalse((home / "config" / "config.json").exists())

        for key in ("alice", "bob"):
            user = state[key]
            home = root / "users" / user["id"]
            work = project_by_id[_db_id(user["work_id"])]
            work_root = home / "project" / work[3]
            note = work_root / "日记" / "今天.md"
            self.assertEqual(_file_digest(note), state["files"][f"{key}_note"])

        alice = state["alice"]
        alice_home = root / "users" / alice["id"]
        alice_work = project_by_id[_db_id(alice["work_id"])]
        alice_work_root = alice_home / "project" / alice_work[3]
        attachment = alice_work_root / state["attachment"]["relative"]
        self.assertEqual(_file_digest(attachment), state["attachment"]["sha256"])
        self.assertTrue((alice_work_root / state["empty_directory"]).is_dir())
        alice_config = _read_json(
            alice_home / "config" / "basic-memory" / "config.json"
        )
        entries = alice_config["projects"]
        active_names = {
            "main" if row[1] == "main" else row[1]
            for row in project_by_id.values()
            if row[5] in {"active", "provisioning"} and row[6] == _db_id(alice["id"])
        }
        self.assertEqual(set(entries), active_names)
        self.assertEqual(alice_config["default_project"], f"p_{alice['work_id']}")
        self.assertEqual(
            Path(entries["main"]["path"]).resolve(),
            (
                alice_home / "project" / project_by_id[_db_id(alice["initial_id"])][3]
            ).resolve(),
        )
        self.assertEqual(
            Path(entries[f"p_{alice['work_id']}"]["path"]).resolve(),
            (alice_home / "project" / "工作资料").resolve(),
        )
        self.assertNotIn(f"p_{state['archived_id']}", entries)
        for value in state["mappings"].values():
            self.assertIsNone(value)

        history = alice_home / "config" / "memora" / "history" / alice["work_id"]
        self.assertTrue(history.is_dir())
        self.assertTrue(any(item.is_file() for item in history.rglob("*")))


def scenario(phase: str, root: Path) -> None:
    from fastapi.testclient import TestClient
    from memora.app import app
    from memora.infrastructure.db.session import upgrade_database

    asyncio.run(upgrade_database())
    check = unittest.TestCase()
    if phase == "seed":
        with TestClient(app) as client:
            _seed(client, root, check)
        return
    with TestClient(app) as client:
        _verify(client, root, check)


def _register(
    client, email: str, check: unittest.TestCase
) -> tuple[dict[str, str], str]:
    response = client.post("/api/register", json=_credentials(email))
    check.assertEqual(response.status_code, 200, response.text)
    headers = _headers(response.json()["access_token"])
    profile = client.get("/api/me", headers=headers)
    check.assertEqual(profile.status_code, 200, profile.text)
    return headers, profile.json()["id"]


def _login(client, email: str, check: unittest.TestCase) -> dict[str, str]:
    response = client.post("/api/login", json=_credentials(email))
    check.assertEqual(response.status_code, 200, response.text)
    return _headers(response.json()["access_token"])


def _create_project(
    client,
    headers: dict[str, str],
    name: str,
    check: unittest.TestCase,
    *,
    shared: bool = False,
) -> str:
    response = client.post(
        PROJECTS,
        headers=headers,
        json={"name": name, "shared": shared, "request_id": str(uuid4())},
    )
    check.assertEqual(response.status_code, 201, response.text)
    return response.json()["id"]


def _write_note(
    client,
    headers: dict[str, str],
    project_id: str,
    path: str,
    content: str,
    check: unittest.TestCase,
) -> dict[str, str]:
    response = client.post(
        f"{PROJECTS}/{project_id}/notes",
        params={"path": path},
        headers=headers,
        json={"content": content},
    )
    check.assertEqual(response.status_code, 200, response.text)
    return response.json()


def _seed(client, root: Path, check: unittest.TestCase) -> None:
    state: dict[str, object] = {}
    users: dict[str, dict[str, str]] = {}
    for key, email in (("alice", "alice@example.org"), ("bob", "bob@example.org")):
        headers, user_id = _register(client, email, check)
        projects = client.get(PROJECTS, headers=headers).json()
        initial = next(item for item in projects if item["is_default"])
        work_id = _create_project(client, headers, "工作资料", check)
        marker = uuid4().hex
        first_content = f"# {key}\n\nmarker:{marker}\n"
        created = _write_note(
            client, headers, work_id, "日记/今天.md", first_content, check
        )
        updated_content = first_content + "\n第二版\n"
        updated = client.put(
            f"{PROJECTS}/{work_id}/notes/日记/今天.md",
            headers=headers,
            json={
                "content": updated_content,
                "expected_sha256": created["sha256"],
            },
        )
        check.assertEqual(updated.status_code, 200, updated.text)
        note_file = _project_root(root, work_id) / "日记" / "今天.md"
        users[key] = {
            "headers": headers,
            "id": user_id,
            "email": email,
            "initial_id": initial["id"],
            "work_id": work_id,
            "marker": marker,
            "note_v1": first_content,
            "note_v2": updated_content,
            "note_sha256": _file_digest(note_file),
        }
        state[key] = {
            "id": user_id,
            "email": email,
            "initial_id": initial["id"],
            "work_id": work_id,
            "marker": marker,
            "note_v1": first_content,
        }
        state.setdefault("files", {})[f"{key}_note"] = _file_digest(note_file)

    alice = users["alice"]
    alice_headers = alice["headers"]
    history = client.get(
        f"{PROJECTS}/{alice['work_id']}/history",
        params={"path": "日记/今天.md"},
        headers=alice_headers,
    )
    check.assertEqual(history.status_code, 200, history.text)
    revisions = history.json()
    check.assertTrue(revisions)
    state["history_revision"] = revisions[0]["id"]

    attachment_relative = "附件/中文说明.txt"
    attachment_root = _project_root(root, alice["work_id"])
    attachment = attachment_root / attachment_relative
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_bytes(("中文附件-" + alice["marker"]).encode("utf-8"))
    empty_directory = "空目录"
    (attachment_root / empty_directory).mkdir()
    state["attachment"] = {
        "relative": attachment_relative,
        "sha256": _file_digest(attachment),
    }
    state["empty_directory"] = empty_directory

    agents: list[dict[str, str]] = []
    for name in ("研究助手", "整理助手"):
        created_agent = client.post(
            "/api/workspace/agents",
            headers=alice_headers,
            json={"name": name, "request_id": str(uuid4())},
        )
        check.assertEqual(created_agent.status_code, 201, created_agent.text)
        agent = created_agent.json()
        token = client.post(
            f"/api/workspace/agents/{agent['id']}/credentials",
            headers=alice_headers,
        )
        check.assertEqual(token.status_code, 201, token.text)
        agents.append(
            {
                "id": agent["id"],
                "project_id": agent["project_id"],
                "token": token.json()["token"],
            }
        )
    state["agents"] = [
        {"id": item["id"], "project_id": item["project_id"]} for item in agents
    ]

    shared_id = _create_project(client, alice_headers, "共享资料", check, shared=True)
    _write_note(
        client,
        alice_headers,
        shared_id,
        "共享/说明.md",
        f"# 共享\n\n{state['alice']['marker']}\n",
        check,
    )
    grant = client.put(
        f"{PROJECTS}/{shared_id}/members/{agents[0]['id']}",
        headers=alice_headers,
        json={"version": 0, "access": "read"},
    )
    check.assertEqual(grant.status_code, 204, grant.text)

    revoked_id = _create_project(
        client, alice_headers, "已撤权资料", check, shared=True
    )
    _write_note(
        client,
        alice_headers,
        revoked_id,
        "共享/撤权.md",
        "# 撤权\n",
        check,
    )
    for version, access in ((0, "read"), (1, "none")):
        response = client.put(
            f"{PROJECTS}/{revoked_id}/members/{agents[1]['id']}",
            headers=alice_headers,
            json={"version": version, "access": access},
        )
        check.assertEqual(response.status_code, 204, response.text)

    archived_id = _create_project(client, alice_headers, "归档资料", check)
    _write_note(
        client,
        alice_headers,
        archived_id,
        "归档/记录.md",
        "# 归档\n",
        check,
    )
    archived = client.delete(f"{PROJECTS}/{archived_id}", headers=alice_headers)
    check.assertEqual(archived.status_code, 200, archived.text)

    for key in ("alice", "bob"):
        switched = client.put(
            f"{PROJECTS}/{users[key]['work_id']}/default",
            headers=users[key]["headers"],
        )
        check.assertEqual(switched.status_code, 200, switched.text)

    state["shared_id"] = shared_id
    state["revoked_id"] = revoked_id
    state["archived_id"] = archived_id
    state["agent_tokens"] = {item["id"]: item["token"] for item in agents}
    with closing(sqlite3.connect(root / "platform.db")) as database:
        mappings = database.execute(
            "SELECT id, memory_project_id FROM project"
        ).fetchall()
    state["mappings"] = {_db_id(row[0]): row[1] for row in mappings}
    _write_json(root / "fixture.json", state)


def _verify(client, root: Path, check: unittest.TestCase) -> None:
    state = _read_json(root / "fixture.json")
    verify: dict[str, object] = {}
    headers_by_key: dict[str, dict[str, str]] = {}
    for key, email in (("alice", "alice@example.org"), ("bob", "bob@example.org")):
        headers = _login(client, email, check)
        headers_by_key[key] = headers
        profile = client.get("/api/me", headers=headers)
        check.assertEqual(profile.status_code, 200, profile.text)
        check.assertEqual(profile.json()["id"], state[key]["id"])
        projects = client.get(PROJECTS, headers=headers).json()
        ids = {item["id"] for item in projects}
        check.assertIn(state[key]["initial_id"], ids)
        check.assertIn(state[key]["work_id"], ids)
        default_id = next(item["id"] for item in projects if item["is_default"])
        check.assertEqual(default_id, state[key]["work_id"])
        note = client.get(
            f"{PROJECTS}/{state[key]['work_id']}/notes/日记/今天.md",
            headers=headers,
        )
        check.assertEqual(note.status_code, 200, note.text)
        check.assertIn(state[key]["marker"], note.json()["content"])
        verify[f"{key}_marker"] = True
    verify["default_switched"] = True

    alice_headers = headers_by_key["alice"]
    archived = client.get(PROJECTS + "/archived", headers=alice_headers).json()
    check.assertIn(state["archived_id"], {item["id"] for item in archived})

    history = client.get(
        f"{PROJECTS}/{state['alice']['work_id']}/history",
        params={"path": "日记/今天.md"},
        headers=alice_headers,
    )
    check.assertEqual(history.status_code, 200, history.text)
    revisions = history.json()
    check.assertIn(state["history_revision"], {item["id"] for item in revisions})
    restored = client.get(
        f"{PROJECTS}/{state['alice']['work_id']}/history",
        params={
            "path": "日记/今天.md",
            "revision": state["history_revision"],
        },
        headers=alice_headers,
    )
    check.assertEqual(restored.status_code, 200, restored.text)
    check.assertEqual(restored.json()["content"], state["alice"]["note_v1"])
    verify["history_restored"] = True

    cross = client.get(
        f"{PROJECTS}/{state['bob']['work_id']}/notes/日记/今天.md",
        headers=alice_headers,
    )
    verify["cross_user_read"] = cross.status_code

    bad_path = client.post(
        f"{PROJECTS}/{state['alice']['work_id']}/notes",
        params={"path": "../escape.md"},
        headers=alice_headers,
        json={"content": "escape"},
    )
    verify["bad_path"] = bad_path.status_code

    agents = {item["id"]: item for item in state["agents"]}
    agent_one = state["agents"][0]
    agent_two = state["agents"][1]
    shared_read = client.get(
        f"/api/agent/v1/projects/{state['shared_id']}/notes/共享/说明.md",
        headers=_headers(state["agent_tokens"][agent_one["id"]]),
    )
    verify["agent_shared_read"] = shared_read.status_code
    revoked_read = client.get(
        f"/api/agent/v1/projects/{state['revoked_id']}/notes/共享/撤权.md",
        headers=_headers(state["agent_tokens"][agent_two["id"]]),
    )
    verify["agent_revoked_read"] = revoked_read.status_code

    offline_sync = client.post(PROJECTS + "/sync", headers=alice_headers)
    check.assertEqual(offline_sync.status_code, 200, offline_sync.text)
    verify["runtime_offline_sync"] = offline_sync.json()["synced"]
    offline_proxy = client.get(
        f"{PROJECTS}/{state['alice']['initial_id']}/memory/search",
        headers=alice_headers,
    )
    verify["runtime_offline_proxy"] = offline_proxy.status_code

    created = client.post(
        PROJECTS,
        headers=alice_headers,
        json={"name": "缺失目录", "request_id": str(uuid4())},
    )
    check.assertEqual(created.status_code, 201, created.text)
    missing_id = created.json()["id"]
    missing_path = _project_root(root, missing_id)
    backup = root / "missing-directory-backup"
    missing_path.rename(backup)
    missing_response = client.get(
        f"{PROJECTS}/{missing_id}/notes/missing.md", headers=alice_headers
    )
    verify["missing_directory_error"] = missing_response.status_code >= 400
    verify["missing_directory_recreated"] = missing_path.exists()
    backup.rename(missing_path)
    archived_missing = client.delete(f"{PROJECTS}/{missing_id}", headers=alice_headers)
    check.assertEqual(archived_missing.status_code, 200, archived_missing.text)

    verify["agents"] = sorted(agents)
    state["verify"] = verify
    _write_json(root / "fixture.json", state)


if __name__ == "__main__":
    scenario(sys.argv[1], Path(sys.argv[2]))
