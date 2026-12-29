"""Opt-in cross-version preflight between two installed Basic Memory versions.

Two environment roots are required and never guessed:

* ``MEMORA_TEST_RUNTIME_ROOT`` -- a data root whose active engine environment is
  the candidate.
* ``MEMORA_TEST_ENGINE_SOURCE_ROOT`` -- an environment directory holding an
  older Basic Memory install that creates the source sandbox.

Every sandbox is a fresh temporary directory inside a new temporary data root,
so no deployment data, user project or real engine database is touched. The
versions must differ; the same version only proves the same-version path and is
reported as skipped instead of being shown as cross-version evidence.
"""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from memora.application.engine_preflight import (
    CapabilityStatus,
    EnginePreflightService,
)
from memora.infrastructure.runtime.environments import (
    active_environment,
    environment_python,
    environment_version,
)
from memora.infrastructure.runtime.packages import CandidateEnvironment


def _configured_root(name: str) -> Path | None:
    value = os.getenv(name)
    return Path(value).resolve() if value else None


CANDIDATE_DATA_ROOT = _configured_root("MEMORA_TEST_RUNTIME_ROOT")
SOURCE_ENVIRONMENT_ROOT = _configured_root("MEMORA_TEST_ENGINE_SOURCE_ROOT")


@unittest.skipUnless(
    CANDIDATE_DATA_ROOT is not None and SOURCE_ENVIRONMENT_ROOT is not None,
    "Set MEMORA_TEST_RUNTIME_ROOT and MEMORA_TEST_ENGINE_SOURCE_ROOT to run "
    "the live cross-version preflight",
)
class LiveEnginePreflightTests(unittest.TestCase):
    """Real 1.x installations, disposable sandboxes, SQLite."""

    def _candidate(self) -> CandidateEnvironment:
        assert CANDIDATE_DATA_ROOT is not None
        selection = active_environment(CANDIDATE_DATA_ROOT)
        version = environment_version(selection.root)
        if not version:
            self.skipTest("The candidate environment has no installed Basic Memory")
        return CandidateEnvironment(
            environment_id=str(uuid4()),
            root=selection.root,
            python=selection.python,
            version=version,
        )

    def _source(self) -> tuple[Path, str]:
        assert SOURCE_ENVIRONMENT_ROOT is not None
        python = environment_python(SOURCE_ENVIRONMENT_ROOT)
        if not python.is_file():
            self.skipTest("The source environment has no interpreter")
        version = environment_version(SOURCE_ENVIRONMENT_ROOT)
        if not version:
            self.skipTest("The source environment has no installed Basic Memory")
        return python, version

    def _preflight(self, mode: str) -> dict[str, object]:
        candidate = self._candidate()
        source_python, source_version = self._source()
        if source_version == candidate.version:
            self.skipTest(
                "Source and candidate installations share a version; set "
                "MEMORA_TEST_ENGINE_SOURCE_ROOT to a different one"
            )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            data_root = Path(folder).resolve()
            service = EnginePreflightService(
                data_root, mode=mode, database="sqlite", timeout=120, interval=0.5
            )
            record = asyncio.run(
                service.preflight_candidate(
                    candidate,
                    source_python=source_python,
                    source_version=source_version,
                )
            )
            payload = record.model_dump(mode="json")
            # Only the durable evidence file may survive: every sandbox, engine
            # process and fixture is gone once the preflight returns.
            self.assertEqual(
                {item.name for item in data_root.iterdir()},
                {"engine-compatibility.json"},
            )
        self.assertNotIn(str(data_root), json.dumps(payload))
        return payload

    def _assert_verified(self, payload: dict[str, object], mode: str) -> None:
        self.assertTrue(payload["verified"], payload["capabilities"])
        self.assertTrue(payload["cross_version"])
        self.assertEqual(payload["kind"], "upgrade")
        self.assertEqual(payload["mode"], mode)
        self.assertEqual(payload["database"], "sqlite")
        self.assertNotEqual(payload["source_version"], payload["target_version"])
        capabilities = {
            item["name"]: item
            for item in payload["capabilities"]  # type: ignore[union-attr]
        }
        for name, item in capabilities.items():
            self.assertIn(
                item["status"],
                {CapabilityStatus.PASSED, CapabilityStatus.NOT_APPLICABLE},
                f"{name} did not pass: {item}",
            )
            if item["status"] == CapabilityStatus.NOT_APPLICABLE:
                self.assertTrue(item["reason"])
        for name in (
            "config_read",
            "engine_start",
            "project_registration",
            "project_isolation",
            "synthetic_write_read",
            "external_file_changes",
            "reindex",
            "fulltext_search",
            "vector_search",
            "hybrid_search",
            "old_files",
            "attachments",
            "metadata",
            "cross_version",
        ):
            self.assertIn(name, capabilities)
        evidence = payload["evidence"]
        assert isinstance(evidence, dict)
        self.assertTrue(evidence["source_manifest_unchanged"])
        self.assertEqual(evidence["users"], 2)

    def test_isolated_cross_version_preflight(self) -> None:
        self._assert_verified(self._preflight("isolated"), "isolated")

    def test_shared_cross_version_preflight(self) -> None:
        self._assert_verified(self._preflight("shared"), "shared")


@unittest.skipUnless(
    CANDIDATE_DATA_ROOT is not None and SOURCE_ENVIRONMENT_ROOT is not None,
    "Set MEMORA_TEST_RUNTIME_ROOT and MEMORA_TEST_ENGINE_SOURCE_ROOT to run "
    "the live controlled switch and rollback drill",
)
class LiveEngineSwitchTests(unittest.TestCase):
    """Real old -> new controlled switch and post-switch rollback (SQLite)."""

    def run_mode(self, mode: str, scenario: str) -> None:
        runtime = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
        source = Path(os.environ["MEMORA_TEST_ENGINE_SOURCE_ROOT"]).resolve()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("MEMORA_", "BMP_"))
            }
            env.update(
                MEMORA_TEST_RUNTIME_ROOT=str(runtime),
                MEMORA_TEST_ENGINE_SOURCE_ROOT=str(source),
                MEMORA_DATA_DIR=str(root),
                MEMORA_ENGINE_MODE=mode,
                MEMORA_SECRET_KEY=("live-switch-secret-" + uuid4().hex + uuid4().hex),
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
            )
            subprocess.run(
                [sys.executable, __file__, str(root), scenario, mode],
                env=env,
                check=True,
                timeout=900,
            )

    def test_isolated_controlled_switch_success(self):
        self.run_mode("isolated", "switch_success")

    def test_shared_controlled_switch_success(self):
        self.run_mode("shared", "switch_success")

    def test_isolated_switch_failure_rolls_back(self):
        self.run_mode("isolated", "switch_rollback")

    def test_shared_switch_failure_rolls_back(self):
        self.run_mode("shared", "switch_rollback")


def _platform_mapping(root: Path, project_id: str) -> tuple[str, str | None]:
    from uuid import UUID

    with closing(sqlite3.connect(root / "platform.db")) as db:
        path, external = db.execute(
            "SELECT root_path, memory_project_id FROM project WHERE id=?",
            (UUID(project_id).hex,),
        ).fetchone()
    return str(path), external


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wait_search(client, base: str, project_id: str, token: str) -> None:
    for _ in range(90):
        response = client.post(
            base + "/search",
            json={"project_ids": [project_id], "q": token, "mode": "indexed"},
        )
        if response.status_code == 200 and token in response.text:
            return
        time.sleep(0.5)
    raise AssertionError(
        f"old version did not index/retrieve {token}: "
        f"status={response.status_code} body={response.text[:300]}"
    )


def _wait_job(client, timeout: float = 600.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    seen: dict[str, object] | None = None
    while time.monotonic() < deadline:
        response = client.get("/api/installation/job")
        if response.status_code != 200:
            raise AssertionError(f"job status failed: {response.status_code}")
        if response.headers.get("cache-control") != "no-store":
            raise AssertionError("job status must be no-store")
        seen = response.json()
        if seen is None:
            time.sleep(0.1)
            continue
        if seen["status"] != "running":
            return seen
        time.sleep(0.2)
    raise AssertionError(f"switch job did not finish: {seen}")


def check_switch_drill(root: Path, mode: str, scenario: str) -> None:
    from fastapi.testclient import TestClient
    from memora import manager
    from memora.app import app
    from memora.application import engine_switch
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.infrastructure.project_storage import RuntimeEnvironments
    from memora.infrastructure.runtime import environments
    from memora.infrastructure.runtime.environments import (
        active_environment,
        environment_python,
        environment_version,
    )
    from memora.infrastructure.runtime.packages import CandidateEnvironment

    check = unittest.TestCase()
    check.assertEqual(DATA_ROOT, root.resolve())
    check.assertFalse(any(root.iterdir()))

    source_root = Path(os.environ["MEMORA_TEST_ENGINE_SOURCE_ROOT"]).resolve()
    old_version = environment_version(source_root)
    candidate_selection = active_environment(
        Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
    )
    candidate_version = environment_version(candidate_selection.root)
    check.assertTrue(old_version and candidate_version)
    # The opt-in drill deliberately exercises a cross-version upgrade, so this
    # isolated subprocess pins the candidate as the platform-supported version.
    environments.PINNED_ENGINE_VERSION = candidate_version
    check.assertNotEqual(old_version, candidate_version)

    # Put both real installations in the disposable data root. The candidate is
    # copied to its final environment UUID path; the old version is the legacy
    # environment selected before any pointer exists.
    shutil.copytree(source_root, root / "basic-memory-runtime", symlinks=True)
    layout = RuntimeEnvironments.for_root(root)
    layout.ensure_environments_root()
    candidate_id = str(uuid4())
    candidate_root = layout.environment_root(candidate_id)
    shutil.copytree(candidate_selection.root, candidate_root, symlinks=True)
    candidate = CandidateEnvironment(
        environment_id=candidate_id,
        root=candidate_root,
        python=environment_python(candidate_root),
        version=candidate_version,
    )
    check.assertEqual(environment_version(root / "basic-memory-runtime"), old_version)
    check.assertEqual(environment_version(candidate.root), candidate_version)

    async def install_candidate(root_arg, *, version, progress):
        check.assertEqual(
            await asyncio.to_thread(lambda: Path(root_arg).resolve()), root
        )
        check.assertEqual(version, candidate_version)
        progress("environment", "")
        return candidate

    engine_switch.install_candidate_for_switch = install_candidate
    asyncio.run(upgrade_database())
    base = "/api/workspace/projects"

    with TestClient(app) as client:
        registration = client.post(
            "/api/register",
            json={
                "email": f"switch-{mode}@example.org",
                "password": secrets.token_hex(16),
            },
        )
        check.assertEqual(registration.status_code, 200, registration.text)
        client.headers["Authorization"] = (
            "Bearer " + registration.json()["access_token"]
        )
        project = client.post(
            base,
            json={"name": "升级演练", "request_id": str(uuid4())},
        )
        check.assertEqual(project.status_code, 201, project.text)
        project_id = project.json()["id"]
        note_rel = "周报/本周.md"
        note_content = "# 升级演练\n\norchidupgrade 原始笔记内容\n"
        note_write = client.post(
            f"{base}/{project_id}/notes",
            params={"path": note_rel},
            json={"content": note_content},
        )
        check.assertEqual(note_write.status_code, 200, note_write.text)

        storage_view = client.get("/api/workspace/storage")
        check.assertEqual(storage_view.status_code, 200, storage_view.text)
        view_before = storage_view.json()
        entry_before = next(
            item for item in view_before["projects"] if item["id"] == project_id
        )
        sync_root_before = view_before["sync_root"]
        relative_before = entry_before["path"]
        project_root_before, _ = _platform_mapping(root, project_id)
        project_root = Path(project_root_before)
        check.assertTrue(project_root.is_dir())
        check.assertTrue(project_root_before.endswith(relative_before.split("/")[-1]))

        attachment = project_root / "附件" / "示例 附件.bin"
        attachment.parent.mkdir(parents=True, exist_ok=True)
        attachment_bytes = b"\x00\xffreal-switch-attachment-" + uuid4().bytes
        attachment.write_bytes(attachment_bytes)

        sync = client.post(base + "/sync")
        check.assertEqual(sync.status_code, 200, sync.text)
        check.assertTrue(sync.json()["synced"], sync.text)
        _wait_search(client, base, project_id, "orchidupgrade")
        time.sleep(1.5)
        _, mapping_before = _platform_mapping(root, project_id)
        check.assertTrue(mapping_before)

        note_digest_before = _digest(project_root / note_rel)
        attachment_digest_before = _digest(attachment)
        config_file = (
            root / "shared-engine" / "config" / "config.json"
            if mode == "shared"
            else next(
                path
                for path in (root / "users").glob("*/config/basic-memory/config.json")
            )
        )
        config_before = json.loads(config_file.read_text(encoding="utf-8"))
        config_projects_before = sorted(
            str(value.get("path") if isinstance(value, dict) else value)
            for value in config_before.get("projects", {}).values()
        )
        old_selection = active_environment(root)
        check.assertTrue(old_selection.legacy)
        check.assertTrue(environment_python(root / "basic-memory-runtime").is_file())
        check.assertTrue(manager._api_processes)

        if scenario == "switch_rollback":
            original_verify = engine_switch.verify_business_runtime

            async def fail_after_rewrite(
                root_arg, storages, *, environment_id, version
            ):
                # The new version genuinely started and served the registry,
                # then the scenario injects rewritten files/config before failing
                # the business verification so rollback must restore everything.
                await original_verify(
                    root_arg,
                    storages,
                    environment_id=environment_id,
                    version=version,
                )
                (project_root / note_rel).write_text(
                    "# 被新版本改写\n\norchidupgrade corrupted\n",
                    encoding="utf-8",
                )
                attachment.write_bytes(b"corrupted-attachment")
                config_file.write_text(
                    json.dumps({"database_backend": "sqlite", "projects": {}}),
                    encoding="utf-8",
                )
                with closing(sqlite3.connect(root / "platform.db")) as db:
                    db.execute(
                        "UPDATE project SET memory_project_id=? WHERE id=?",
                        ("corrupted-mapping", UUID(project_id).hex),
                    )
                    db.commit()
                raise engine_switch.EngineSwitchError("business_verification_failed")

            engine_switch.verify_business_runtime = fail_after_rewrite

        response = client.post(
            f"/api/installation/upgrade?version={candidate_version}",
            headers={"Idempotency-Key": f"live-{mode}-{scenario}"},
        )
        check.assertEqual(response.status_code, 202, response.text)
        job = _wait_job(client)

        # Paths, sync root and project mapping are always preserved.
        storage_after = client.get("/api/workspace/storage")
        check.assertEqual(storage_after.status_code, 200, storage_after.text)
        view_after = storage_after.json()
        entry_after = next(
            item for item in view_after["projects"] if item["id"] == project_id
        )
        check.assertEqual(view_after["sync_root"], sync_root_before)
        check.assertEqual(entry_after["path"], relative_before)
        project_root_after, mapping_after = _platform_mapping(root, project_id)
        check.assertEqual(project_root_after, project_root_before)
        check.assertEqual(mapping_after, mapping_before)
        check.assertTrue(mapping_after)
        read_after = client.get(f"{base}/{project_id}/notes/{note_rel}")
        check.assertEqual(read_after.status_code, 200, read_after.text)
        check.assertIn("orchidupgrade", read_after.json()["content"])

        if scenario == "switch_success":
            check.assertEqual(job["status"], "succeeded", job)
            check.assertEqual(job["stage"], "completed", job)
            check.assertEqual(job["version"], candidate_version)
            check.assertEqual(job["previous_version"], old_version)
            check.assertEqual(job["candidate_environment_id"], candidate_id)
            check.assertFalse(job["maintenance"])
            check.assertEqual(job["recovery"]["status"], "not_required")
            selection = active_environment(root)
            check.assertFalse(selection.legacy)
            check.assertEqual(selection.environment_id, candidate_id)
            check.assertEqual(selection.version, candidate_version)
            check.assertTrue(
                environment_python(root / "basic-memory-runtime").is_file()
            )
            check.assertEqual(_digest(project_root / note_rel), note_digest_before)
            check.assertEqual(_digest(attachment), attachment_digest_before)
            check.assertTrue(
                client.get(f"{base}/{project_id}/notes/{note_rel}").status_code in {200}
            )
            check.assertFalse((root / "engine-recovery" / str(job["id"])).exists())
        else:
            check.assertEqual(job["status"], "rolled_back", job)
            check.assertEqual(job["failed_stage"], "business_verification", job)
            check.assertEqual(job["recovery"]["status"], "restored", job)
            check.assertFalse(job["maintenance"])
            check.assertFalse(manager.switch_maintenance_active())
            selection = active_environment(root)
            check.assertTrue(selection.legacy)
            check.assertIsNone(selection.environment_id)
            check.assertEqual(environment_version(selection.root), old_version)
            check.assertFalse(layout.pointer_file.exists())
            check.assertEqual(_digest(project_root / note_rel), note_digest_before)
            check.assertEqual(_digest(attachment), attachment_digest_before)
            check.assertFalse(
                candidate.root.exists(),
                msg=f"job={job} envs={list(layout.environments_root.iterdir())}",
            )
            config_after = json.loads(config_file.read_text(encoding="utf-8"))
            check.assertEqual(
                config_after.get("database_backend", "sqlite"),
                config_before.get("database_backend", "sqlite"),
            )
            check.assertEqual(
                sorted(
                    str(value.get("path") if isinstance(value, dict) else value)
                    for value in config_after.get("projects", {}).values()
                ),
                config_projects_before,
            )
            # The old version is actually serving the restored data again.
            check.assertTrue(manager._api_processes)
            _wait_search(client, base, project_id, "orchidupgrade")
            dashboard = client.get("/api/dashboard?project_id=" + project_id)
            check.assertEqual(dashboard.status_code, 200, dashboard.text)
            check.assertTrue(dashboard.json()["runtime"]["running"])
            check.assertNotIn(str(root), json.dumps(job, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 3:
        check_switch_drill(Path(sys.argv[1]), sys.argv[3], sys.argv[2])
    else:
        unittest.main()
