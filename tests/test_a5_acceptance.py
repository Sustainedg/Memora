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
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import NoReturn
from uuid import UUID, uuid4

PASSWORD = "{{SECRET_a5drill9w2m4}}"
SECRET = "{{SECRET_a5drill4h7qz}}"
PROJECTS = "/api/workspace/projects"
INITIAL_PROJECT_NAME = "个人知识库"
DRILL_TOKEN_ENV = "MEMORA_TEST_A5_DRILL_TOKEN"
DRILL_MARKER = "a5-drill.json"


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


def _drill_env(
    root: Path,
    token: str,
    *,
    data_dir: Path | None = None,
    database: Path | None = None,
    mode: str = "isolated",
) -> dict[str, str]:
    env = _clean_env()
    target_data = data_dir if data_dir is not None else root
    target_database = database if database is not None else root / "platform.db"
    env.update(
        MEMORA_DATA_DIR=str(target_data),
        MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{target_database.as_posix()}",
        MEMORA_SECRET_KEY=SECRET,
        MEMORA_ENGINE_MODE=mode,
        MEMORA_TEST_A5_DRILL_TOKEN=token,
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
        PYTHONUTF8="1",
    )
    return env


def _stage_env(root: Path, token: str) -> dict[str, str]:
    env = _drill_env(root, token)
    runtime = os.environ.get("MEMORA_TEST_RUNTIME_ROOT")
    if runtime:
        env["MEMORA_TEST_RUNTIME_ROOT"] = str(Path(runtime).resolve())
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


def _claim_drill_root(root: Path) -> str:
    """Mark a directory as this drill's own target before spawning a phase."""
    root.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(16)
    _write_json(root / DRILL_MARKER, {"token": token, "root": str(root.resolve())})
    return token


def _guard_phase_target(root: Path, phase: str) -> None:
    """Refuse to touch anything except this drill's own explicit installation."""
    from memora.infrastructure import environment
    from memora.infrastructure.deployment import data_root, load_config
    from sqlalchemy.engine import make_url

    def refuse(message: str) -> NoReturn:
        raise SystemExit(f"A5 drill target check failed ({phase}): {message}")

    target = root.resolve()
    if not target.is_dir():
        refuse("target directory does not exist")
    token = os.environ.get(DRILL_TOKEN_ENV, "")
    marker = target / DRILL_MARKER
    if not token or not marker.is_file():
        refuse("target is not owned by this drill")
    try:
        owner = _read_json(marker)
    except (OSError, ValueError) as error:
        refuse(f"invalid drill marker: {error}")
    if (
        owner.get("token") != token
        or Path(str(owner.get("root", ""))).resolve() != target
    ):
        refuse("drill marker does not match the target")
    actual = data_root().resolve()
    if actual != target:
        refuse(f"active data root is {actual}, expected {target}")
    for name in ("deployment.json", "setup.code"):
        if (target / name).exists():
            refuse(f"unexpected wizard file: {name}")
    expected_database = (target / "platform.db").resolve()
    raw_database = environment.get("DATABASE_URL")
    if raw_database:
        parsed = make_url(raw_database)
        if (
            parsed.get_backend_name() != "sqlite"
            or not parsed.database
            or parsed.database == ":memory:"
            or Path(parsed.database).resolve() != expected_database
        ):
            refuse("database URL does not target the drill database")
    if phase == "interrupt":
        for name in ("platform.db", "deployment.pending"):
            if (target / name).exists():
                refuse(f"interrupt drill requires an empty target, found {name}")
        return
    config = load_config(target)
    if config is None:
        refuse("drill requires explicit deployment configuration")
    if config.root.resolve() != target:
        refuse("deployment configuration root does not match the target")
    if config.shared:
        refuse("drill requires isolated engine mode")
    parsed = make_url(config.database_url)
    if (
        parsed.get_backend_name() != "sqlite"
        or not parsed.database
        or parsed.database == ":memory:"
        or Path(parsed.database).resolve() != expected_database
    ):
        refuse("deployment database does not target the drill database")
    if phase == "seed":
        for name in ("platform.db", "fixture.json"):
            if (target / name).exists():
                refuse(f"seed drill requires a fresh target, found {name}")
    elif phase == "restart":
        for name in ("platform.db", "fixture.json"):
            if not (target / name).is_file():
                refuse(f"restart drill requires seed output, missing {name}")
    else:
        refuse(f"unknown phase: {phase}")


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


def _project_paths(root: Path) -> dict[str, str]:
    with closing(sqlite3.connect(root / "platform.db")) as database:
        rows = database.execute(
            "SELECT id, root_path FROM project ORDER BY id"
        ).fetchall()
    return {str(UUID(str(row[0]))): row[1] for row in rows}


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
    payload: dict[str, object] = {}
    current: dict[str, object] = {}
    for _ in range(600):
        snapshot = client.get(
            "/api/workspace/vector-job",
            params={"project_id": project_id},
            headers=headers,
        )
        check.assertEqual(snapshot.status_code, 200, snapshot.text)
        payload = snapshot.json()
        current = payload["job"]
        check.assertIsNotNone(current)
        check.assertEqual(current["id"], job["id"], current)
        if current["status"] != "running":
            break
        time.sleep(0.2)
    else:
        check.fail(f"vector job {job['id']} did not finish in time: {current}")
    check.assertEqual(current["id"], job["id"], current)
    check.assertEqual(current["status"], "succeeded", current)
    return payload


def _search_until(
    client,
    headers: dict[str, str],
    project_id: str,
    query: str,
    marker: str,
    forbidden: str,
    check: unittest.TestCase,
) -> list[dict[str, object]]:
    import time

    hits: list[dict[str, object]] = []
    for _ in range(60):
        response = client.post(
            f"{PROJECTS}/search",
            json={"project_ids": [project_id], "q": query, "mode": "indexed"},
            headers=headers,
        )
        check.assertEqual(response.status_code, 200, response.text)
        hits = response.json()
        if _validate_search_hits(hits, project_id, marker, forbidden, check):
            break
        time.sleep(0.5)
    else:
        raise AssertionError(
            "indexed search did not return the expected marker "
            f"{marker} for project {project_id}: {hits!r}"
        )
    matched = [hit for hit in hits if marker in _hit_text(hit)]
    check.assertEqual(len(matched), 1, matched)
    return hits


def _validate_search_hits(
    hits: list[dict[str, object]],
    project_id: str,
    marker: str,
    forbidden: str,
    check: unittest.TestCase,
) -> bool:
    """Validate one poll response before waiting for a later one."""
    matched = 0
    for hit in hits:
        check.assertEqual(hit.get("project_id"), project_id, hit)
        text = _hit_text(hit)
        check.assertNotIn(forbidden, text)
        if marker in text:
            matched += 1
    check.assertLessEqual(matched, 1, hits)
    return matched == 1


def _hit_text(hit: dict[str, object]) -> str:
    return str(hit.get("preview", "")) + str(hit.get("path", ""))


def _seed_phase(root: Path) -> None:
    """空库初始化 → 注册 → 建库与写入 → 索引 → 保存目录/ID/摘要/映射。"""
    _guard_phase_target(root, "seed")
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
            client,
            admin,
            work_id,
            "兽医",
            f"adminmarker:{admin_marker}",
            f"membermarker:{member_marker}",
            check,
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
            "project_paths": _project_paths(root),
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
    _guard_phase_target(root, "restart")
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

        # 同卷同路径：所有项目 root_path 与重启前快照逐项一致。
        check.assertEqual(_project_paths(root), state["project_paths"])
        for project_id, expected_path in state["project_paths"].items():
            check.assertTrue(Path(expected_path).is_dir(), project_id)
        with closing(sqlite3.connect(root / "platform.db")) as database:
            row = database.execute(
                "SELECT root_path, memory_project_id FROM project WHERE id = ?",
                (UUID(work_id).hex,),
            ).fetchone()
        check.assertEqual(row[0], state["project_paths"][work_id])
        check.assertEqual(row[1], state["memory_project_id"])

        # 再次检索：重启后索引仍命中同一标记。
        hits = _search_until(
            client,
            admin,
            work_id,
            "兽医",
            f"adminmarker:{state['admin']['marker']}",
            f"membermarker:{state['member']['marker']}",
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
            work_id,
            "兽医",
            f"adminmarker:{state['admin']['marker']}",
            f"membermarker:{state['member']['marker']}",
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
    _guard_phase_target(root, "interrupt")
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
            token = _claim_drill_root(root)
            env = _stage_env(root, token)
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
            root = Path(temporary)
            token = _claim_drill_root(root)
            subprocess.run(
                [sys.executable, __file__, "interrupt", str(root)],
                env=_stage_env(root, token),
                check=True,
                timeout=300,
            )


class A5DrillIsolationTests(unittest.TestCase):
    """Mismatched targets must fail before any migration or registration."""

    def _seed(
        self, target: Path, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, __file__, "seed", str(target)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    @staticmethod
    def _names(path: Path) -> list[str]:
        return sorted(item.name for item in path.iterdir())

    def test_argument_and_environment_directory_mismatch_writes_nothing(self) -> None:
        with (
            tempfile.TemporaryDirectory() as target_dir,
            tempfile.TemporaryDirectory() as env_dir,
        ):
            target, other = Path(target_dir), Path(env_dir)
            token = _claim_drill_root(target)
            result = self._seed(
                target,
                _drill_env(
                    target,
                    token,
                    data_dir=other,
                    database=other / "platform.db",
                ),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("A5 drill target check failed", result.stderr)
            self.assertEqual(self._names(other), [])
            self.assertEqual(self._names(target), [DRILL_MARKER])

    def test_database_mismatch_writes_nothing(self) -> None:
        with (
            tempfile.TemporaryDirectory() as target_dir,
            tempfile.TemporaryDirectory() as env_dir,
        ):
            target, other = Path(target_dir), Path(env_dir)
            token = _claim_drill_root(target)
            result = self._seed(
                target,
                _drill_env(
                    target,
                    token,
                    database=other / "platform.db",
                ),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("A5 drill target check failed", result.stderr)
            self.assertEqual(self._names(other), [])
            self.assertEqual(self._names(target), [DRILL_MARKER])

    def test_engine_mode_mismatch_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as target_dir:
            target = Path(target_dir)
            token = _claim_drill_root(target)
            result = self._seed(
                target,
                _drill_env(target, token, mode="shared"),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("A5 drill target check failed", result.stderr)
            self.assertEqual(self._names(target), [DRILL_MARKER])

    def test_unowned_target_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as target_dir:
            target = Path(target_dir)
            result = self._seed(
                target,
                _drill_env(target, secrets.token_hex(16)),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("A5 drill target check failed", result.stderr)
            self.assertEqual(self._names(target), [])


class _JsonResponse:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self) -> object:
        return self._payload


class _SearchClient:
    def __init__(self, responses: list[list[dict[str, object]]]) -> None:
        self.responses = iter(responses)
        self.calls = 0

    def post(self, *_args: object, **_kwargs: object) -> _JsonResponse:
        self.calls += 1
        return _JsonResponse(next(self.responses))


class _IndexJobClient:
    def __init__(self, job_id: str, snapshots: list[dict[str, object]]) -> None:
        self.job_id = job_id
        self.snapshots = iter(snapshots)
        self.get_calls = 0

    def post(self, *_args: object, **_kwargs: object) -> _JsonResponse:
        return _JsonResponse({"id": self.job_id}, status_code=202)

    def get(self, *_args: object, **_kwargs: object) -> _JsonResponse:
        self.get_calls += 1
        return _JsonResponse(next(self.snapshots))


class A5DrillAssertionTests(unittest.TestCase):
    """Counterexamples for the acceptance polling helpers themselves."""

    def test_search_poll_rejects_other_project_on_an_early_response(self) -> None:
        client = _SearchClient(
            [
                [
                    {
                        "project_id": "other",
                        "preview": "adminmarker:abc",
                        "path": "a.md",
                    }
                ],
                [
                    {
                        "project_id": "target",
                        "preview": "adminmarker:abc",
                        "path": "b.md",
                    }
                ],
            ]
        )
        with self.assertRaises(AssertionError):
            _search_until(
                client,
                {},
                "target",
                "兽医",
                "adminmarker:abc",
                "membermarker:xyz",
                unittest.TestCase(),
            )
        self.assertEqual(client.calls, 1)

    def test_search_poll_rejects_forbidden_marker_on_an_early_response(self) -> None:
        client = _SearchClient(
            [
                [
                    {
                        "project_id": "target",
                        "preview": "adminmarker:abc",
                        "path": "a.md",
                    },
                    {
                        "project_id": "target",
                        "preview": "membermarker:xyz",
                        "path": "b.md",
                    },
                ],
                [
                    {
                        "project_id": "target",
                        "preview": "adminmarker:abc",
                        "path": "a.md",
                    }
                ],
            ]
        )
        with self.assertRaises(AssertionError):
            _search_until(
                client,
                {},
                "target",
                "兽医",
                "adminmarker:abc",
                "membermarker:xyz",
                unittest.TestCase(),
            )
        self.assertEqual(client.calls, 1)

    def test_index_job_rejects_a_different_succeeded_job(self) -> None:
        client = _IndexJobClient(
            "expected",
            [{"job": {"id": "other", "status": "succeeded"}}],
        )
        with self.assertRaises(AssertionError):
            _index_job(client, {}, "project", unittest.TestCase())
        self.assertEqual(client.get_calls, 1)

    def test_index_job_accepts_its_own_succeeded_job(self) -> None:
        client = _IndexJobClient(
            "expected",
            [
                {"job": {"id": "expected", "status": "running"}},
                {"job": {"id": "expected", "status": "succeeded"}},
            ],
        )
        result = _index_job(client, {}, "project", unittest.TestCase())
        self.assertEqual(result["job"], {"id": "expected", "status": "succeeded"})
        self.assertEqual(client.get_calls, 2)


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
