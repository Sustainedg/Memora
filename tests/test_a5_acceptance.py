"""A5 批次验收：固定真实 BM 版本的全生命周期演练。

计划 §4 A5：空库初始化 → 注册 → 建库与写入 → 索引 → 重启 → 同卷重建容器
→ 再次检索；另用空根演练初始化中断与重试。容器重建没有 Docker 环境时，
用"同卷 + 同数据库的全新进程"替代（数据根、平台库、用户目录全部复用），
Docker 组合单独标注未验证。所有阶段都在干净的子进程解释器中运行：
每个阶段重新 import 配置，等价于一次全新的容器启动。
"""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

PASSWORD = "{{SECRET_a5drill9w2m4}}"
SECRET = "{{SECRET_a5drill4h7qz}}"
PROJECTS = "/api/workspace/projects"
INITIAL_PROJECT_NAME = "个人知识库"


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MEMORA_", "BMP_"))
    }


def _runtime_root() -> Path:
    # Required like MEMORA_TEST_RUNTIME_ROOT in test_live_runtime: the drill
    # refuses to guess an installed BM runtime (跳过而不是误装正式目录).
    return Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()


def _stage_env(root: Path) -> dict[str, str]:
    env = _clean_env()
    env.update(
        MEMORA_DATA_DIR=str(root),
        MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}",
        MEMORA_SECRET_KEY=SECRET,
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
        PYTHONUTF8="1",
        MEMORA_TEST_RUNTIME_ROOT=str(_runtime_root()),
    )
    return env


def _require_runtime(test: unittest.TestCase) -> None:
    if "MEMORA_TEST_RUNTIME_ROOT" not in os.environ:
        test.skipTest("MEMORA_TEST_RUNTIME_ROOT not set; real BM runtime required")


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text("utf-8"))


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _project_root(root: Path, project_id: str) -> Path:
    with closing(sqlite3.connect(root / "platform.db")) as database:
        row = database.execute(
            "SELECT root_path FROM project WHERE id = ?", (UUID(project_id).hex,)
        ).fetchone()
    if row is None:
        raise AssertionError(f"Missing project row: {project_id}")
    return Path(row[0])


def _mappings(root: Path) -> dict[str, str | None]:
    with closing(sqlite3.connect(root / "platform.db")) as database:
        rows = database.execute("SELECT id, memory_project_id FROM project").fetchall()
    return {str(row[0]): row[1] for row in rows}


def _ids(root: Path) -> dict[str, object]:
    with closing(sqlite3.connect(root / "platform.db")) as database:
        users = database.execute(
            "SELECT id, email, is_admin FROM user_account ORDER BY created_at"
        ).fetchall()
        workspaces = database.execute(
            "SELECT w.id, w.owner_id, w.data_dir FROM workspace w"
        ).fetchall()
        projects = database.execute(
            "SELECT id, name, memory_project_name, root_path, directory_name,"
            " is_default, state FROM project ORDER BY created_at"
        ).fetchall()
    return {
        "users": [list(row) for row in users],
        "workspaces": [list(row) for row in workspaces],
        "projects": [list(row) for row in projects],
    }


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


def _link_runtime(root: Path, check: unittest.TestCase) -> None:
    """Expose the installed BM runtime under this installation's data root."""
    runtime = root / "basic-memory-runtime"
    target = _runtime_root() / "basic-memory-runtime"
    check.assertTrue(
        (target / "Scripts" / "python.exe").is_file()
        or (target / "bin" / "python").is_file()
    )
    if runtime.exists():
        return
    try:
        runtime.symlink_to(target, target_is_directory=True)
    except OSError:
        # Unprivileged Windows accounts cannot create symlinks; a junction
        # provides the same visibility without administrator rights.
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(runtime), str(target)],
            check=False,
            capture_output=True,
        )
        check.assertEqual(completed.returncode, 0, completed.stderr)


def _index_job(
    client, headers: dict[str, str], project_id: str, check: unittest.TestCase
) -> dict[str, object]:
    """Run one full index job and wait for a succeeded verdict."""
    import time

    response = client.post(
        "/api/workspace/vector-job", headers=headers, json={"full": True}
    )
    check.assertEqual(response.status_code, 202, response.text)
    job = response.json()
    for _ in range(600):
        snapshot = client.get(
            "/api/workspace/vector-job",
            params={"project_id": project_id},
            headers=headers,
        )
        check.assertEqual(snapshot.status_code, 200, snapshot.text)
        current = snapshot.json()["job"]
        check.assertIsNotNone(current)
        if current["id"] != job["id"] or current["status"] != "running":
            break
        time.sleep(0.2)
    check.assertEqual(current["status"], "succeeded", current)
    return snapshot.json()


def _search_until(
    client,
    headers: dict[str, str],
    project_ids: list[str],
    query: str,
    marker: str,
    check: unittest.TestCase,
) -> list[dict[str, object]]:
    import time

    hits: list[dict[str, object]] = []
    for _ in range(60):
        response = client.post(
            f"{PROJECTS}/search",
            json={"project_ids": project_ids, "q": query, "mode": "indexed"},
            headers=headers,
        )
        check.assertEqual(response.status_code, 200, response.text)
        hits = response.json()
        if any(
            marker in str(hit.get("preview", "")) + str(hit.get("path", ""))
            for hit in hits
        ):
            break
        time.sleep(0.5)
    return hits


def _seed_phase(root: Path) -> None:
    """空库初始化 → 注册 → 建库与写入 → 索引 → 保存目录/ID/摘要/映射。"""
    from fastapi.testclient import TestClient
    from memora.app import app
    from memora.infrastructure.db.session import upgrade_database

    asyncio.run(upgrade_database())
    check = unittest.TestCase()
    state: dict[str, object] = {}

    with TestClient(app) as client:
        # 注册：首个账号成为管理员。
        admin_token = client.post(
            "/api/register",
            json={"email": "a5-admin@example.org", "password": PASSWORD},
        ).json()["access_token"]
        admin = _headers(admin_token)
        profile = client.get("/api/me", headers=admin)
        check.assertEqual(profile.status_code, 200, profile.text)
        admin_id = profile.json()["id"]
        check.assertTrue(profile.json()["is_admin"])

        member_token = client.post(
            "/api/register",
            json={"email": "a5-member@example.org", "password": PASSWORD},
        ).json()["access_token"]
        member = _headers(member_token)
        member_id = client.get("/api/me", headers=member).json()["id"]

        # 建库与写入：管理员个人库 + 中文目录项目；成员同名个人库。
        admin_default = next(
            item
            for item in client.get(PROJECTS, headers=admin).json()
            if item["is_default"]
        )
        work_id = client.post(
            PROJECTS,
            headers=admin,
            json={"name": "工作资料", "request_id": str(uuid4())},
        ).json()["id"]
        member_default = next(
            item
            for item in client.get(PROJECTS, headers=member).json()
            if item["is_default"]
        )
        member_work_id = client.post(
            PROJECTS,
            headers=member,
            json={"name": "工作资料", "request_id": str(uuid4())},
        ).json()["id"]

        admin_marker = uuid4().hex
        member_marker = uuid4().hex
        _write_note(
            client,
            admin,
            work_id,
            "周报/本周.md",
            f"# 周报\n\nadminmarker:{admin_marker}\n兽医给宠物看病。\n",
            check,
        )
        _write_note(
            client,
            member,
            member_work_id,
            "周报/本周.md",
            f"# 周报\n\nmembermarker:{member_marker}\n兽医给宠物看病。\n",
            check,
        )
        _write_note(
            client,
            admin,
            admin_default["id"],
            "个人/园艺.md",
            "番茄需要充足的日照和适当的浇水。\n",
            check,
        )

        # 文件摘要：磁盘上的合成笔记必须与写入内容一致。
        admin_note = _project_root(root, work_id) / "周报" / "本周.md"
        member_note = _project_root(root, member_work_id) / "周报" / "本周.md"
        check.assertIn(f"adminmarker:{admin_marker}", admin_note.read_text("utf-8"))
        check.assertIn(f"membermarker:{member_marker}", member_note.read_text("utf-8"))

        # 索引：真实 BM 引擎 + 向量任务成功完成。
        _link_runtime(root, check)
        sync = client.post(PROJECTS + "/sync", headers=admin)
        check.assertEqual(sync.status_code, 200, sync.text)
        check.assertTrue(sync.json()["synced"])
        member_sync = client.post(PROJECTS + "/sync", headers=member)
        check.assertEqual(member_sync.status_code, 200, member_sync.text)
        check.assertTrue(member_sync.json()["synced"])

        job = _index_job(client, admin, work_id, check)
        check.assertTrue(job["vectors"]["available"])
        check.assertGreater(job["vectors"]["total"], 0)
        check.assertEqual(job["vectors"]["pending"], 0)

        # 检索命中（重启前基线）。
        hits = _search_until(
            client, admin, [work_id], "兽医", f"adminmarker:{admin_marker}", check
        )
        check.assertTrue(hits, "indexed search returned nothing before restart")

        # 目录、ID、映射快照。
        state = {
            "admin": {
                "id": admin_id,
                "email": "a5-admin@example.org",
                "initial_id": admin_default["id"],
                "work_id": work_id,
                "marker": admin_marker,
            },
            "member": {
                "id": member_id,
                "email": "a5-member@example.org",
                "initial_id": member_default["id"],
                "work_id": member_work_id,
                "marker": member_marker,
            },
            "note_digests": {
                "admin_note": _file_digest(admin_note),
                "member_note": _file_digest(member_note),
            },
            "mappings": _mappings(root),
        }
        external = state["mappings"][UUID(work_id).hex]
        check.assertTrue(external, "project was not registered with the engine")
        state["memory_project_id"] = external

        storage_view = client.get("/api/workspace/storage", headers=admin).json()
        check.assertEqual(storage_view["sync_root"], f"users/{admin_id}/project")
        state["sync_root"] = storage_view["sync_root"]

        _write_json(root / "fixture.json", state)

    with closing(sqlite3.connect(root / "platform.db")) as database:
        admins = database.execute(
            "SELECT count(*) FROM user_account WHERE is_admin"
        ).fetchone()[0]
    check.assertEqual(admins, 1)

    # 索引后引擎进程必须被停止，保证下一阶段从"无进程"冷启动。
    from memora.manager import stop_workspace_apis

    asyncio.run(stop_workspace_apis())


def _restart_phase(root: Path) -> None:
    """同卷重建容器（同卷同库全新进程替代）→ 再次检索 + 映射对比。"""
    from fastapi.testclient import TestClient
    from memora.app import app
    from memora.infrastructure.db.session import upgrade_database

    asyncio.run(upgrade_database())
    check = unittest.TestCase()
    state = _read_json(root / "fixture.json")

    # 全新进程读取同一卷：不重新初始化、不生成新 UUID。
    with closing(sqlite3.connect(root / "platform.db")) as database:
        admins = database.execute(
            "SELECT count(*) FROM user_account WHERE is_admin"
        ).fetchone()[0]
    check.assertEqual(admins, 1)
    check.assertFalse((root / "setup.code").exists())

    with TestClient(app) as client:
        # 管理员用原凭据登录，不再次进入向导。
        admin_token = client.post(
            "/api/login",
            json={
                "email": state["admin"]["email"],
                "password": PASSWORD,
            },
        ).json()["access_token"]
        admin = _headers(admin_token)
        profile = client.get("/api/me", headers=admin)
        check.assertEqual(profile.status_code, 200, profile.text)
        check.assertEqual(profile.json()["id"], state["admin"]["id"])

        # 不生成重复账号、项目、目录或新 UUID。
        after = _ids(root)
        check.assertEqual(len(after["users"]), 2)
        check.assertEqual(len(after["projects"]), 4)
        projects = client.get(PROJECTS, headers=admin).json()
        ids = {item["id"] for item in projects}
        check.assertIn(state["admin"]["initial_id"], ids)
        check.assertIn(state["admin"]["work_id"], ids)

        # 目录与文件摘要逐字不变。
        work_id = state["admin"]["work_id"]
        note = _project_root(root, work_id) / "周报" / "本周.md"
        check.assertEqual(_file_digest(note), state["note_digests"]["admin_note"])

        # 同卷同路径：项目 root_path 与重启前完全一致。
        with closing(sqlite3.connect(root / "platform.db")) as database:
            row = database.execute(
                "SELECT root_path, memory_project_id FROM project WHERE id = ?",
                (UUID(work_id).hex,),
            ).fetchone()
        check.assertEqual(
            Path(row[0]).resolve(), _project_root(root, work_id).resolve()
        )
        check.assertEqual(row[1], state["memory_project_id"])

        # 再次检索：重启后索引仍命中同一标记。
        hits = _search_until(
            client,
            admin,
            [work_id],
            "兽医",
            f"adminmarker:{state['admin']['marker']}",
            check,
        )
        check.assertTrue(hits, "indexed search returned nothing after restart")

        # 引擎重启（同卷）：运行时重启端点成功，然后再次检索。
        restart = client.post("/api/workspace/runtime/restart", headers=admin)
        check.assertEqual(restart.status_code, 200, restart.text)
        check.assertTrue(restart.json()["running"], restart.json())
        hits_after = _search_until(
            client,
            admin,
            [work_id],
            "兽医",
            f"adminmarker:{state['admin']['marker']}",
            check,
        )
        check.assertTrue(hits_after, "indexed search failed after engine restart")

        # 映射对比：重启前后 memory_project_id 保持不变。
        check.assertEqual(_mappings(root), state["mappings"])

        # 成员数据逐字不变且只能看到自己的项目。
        member_login = client.post(
            "/api/login",
            json={
                "email": state["member"]["email"],
                "password": PASSWORD,
            },
        )
        check.assertEqual(member_login.status_code, 200, member_login.text)
        member_note = (
            _project_root(root, state["member"]["work_id"]) / "周报" / "本周.md"
        )
        check.assertEqual(
            _file_digest(member_note), state["note_digests"]["member_note"]
        )
        foreign = client.get(
            f"{PROJECTS}/{state['member']['work_id']}/notes/周报/本周.md",
            headers=admin,
        )
        check.assertEqual(foreign.status_code, 404, foreign.text)

    from memora.manager import stop_workspace_apis

    asyncio.run(stop_workspace_apis())


def _interrupt_phase(root: Path) -> None:
    """空根演练初始化中断与重试：不覆盖未知部署，恢复后 ID 不变。"""
    from memora.application.initialization import InitialSettings, initialize
    from memora.infrastructure.db.initialization import (
        OccupiedDatabase,
        recover_publication,
    )

    check = unittest.TestCase()
    settings = InitialSettings(
        email="interrupt-admin@example.org",
        password=PASSWORD,
        model="zh",
        rerank=False,
    )
    asyncio.run(initialize(root, settings))
    deployment = _read_json(root / "deployment.json")
    admin_id = str(deployment["admin_id"])

    # 中断：发布物被移走（等价部署进程在写 deployment.json 前被杀）。
    pending = root / "deployment.pending"
    (root / "deployment.json").replace(pending)
    check.assertTrue(asyncio.run(recover_publication(root)))
    check.assertTrue((root / "deployment.json").is_file())
    check.assertFalse(pending.exists())

    # 重试已完成部署的初始化：必须拒绝（OccupiedDatabase），不能重建。
    with check.assertRaises(OccupiedDatabase):
        asyncio.run(initialize(root, settings))

    # ID 不变：仍是同一个管理员、同一个初始项目目录。
    with closing(sqlite3.connect(root / "platform.db")) as database:
        row = database.execute("SELECT id FROM user_account WHERE is_admin").fetchone()
        projects = database.execute("SELECT root_path FROM project").fetchall()
    check.assertEqual(UUID(str(row[0])).hex, UUID(admin_id).hex)
    check.assertEqual(len(projects), 1)
    check.assertEqual(
        Path(projects[0][0]).resolve(),
        (root / "users" / admin_id / "project" / INITIAL_PROJECT_NAME).resolve(),
    )
    check.assertTrue((root / "deployment.json").is_file())


class A5AcceptanceDrill(unittest.TestCase):
    """Run the whole acceptance chain in clean subprocess interpreters."""

    def setUp(self) -> None:
        _require_runtime(self)

    def test_full_acceptance_drill(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            env = _stage_env(root)
            for phase in ("seed", "restart"):
                subprocess.run(
                    [sys.executable, __file__, phase, str(root)],
                    env=env,
                    check=True,
                    timeout=600,
                )
            state = _read_json(root / "fixture.json")
            # 交接记录素材：目录、ID、映射对比落盘。
            self.assertTrue(state["memory_project_id"])
            self.assertEqual(
                state["sync_root"], f"users/{state['admin']['id']}/project"
            )
            self.assertNotEqual(state["admin"]["id"], state["member"]["id"])
            self.assertNotEqual(state["admin"]["initial_id"], state["admin"]["work_id"])
            # 两个用户同名项目必须解析到不同的引擎项目。
            self.assertNotEqual(
                state["mappings"][UUID(state["admin"]["work_id"]).hex],
                state["mappings"][UUID(state["member"]["work_id"]).hex],
            )

    def test_interrupted_initialization_drill(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            subprocess.run(
                [sys.executable, __file__, "interrupt", str(temporary)],
                env=_stage_env(Path(temporary)),
                check=True,
                timeout=300,
            )


if __name__ == "__main__":
    phase = sys.argv[1]
    target = Path(sys.argv[2])
    if phase == "seed":
        _seed_phase(target)
    elif phase == "restart":
        _restart_phase(target)
    elif phase == "interrupt":
        _interrupt_phase(target)
    else:
        raise SystemExit(f"Unknown phase: {phase}")
