"""Fresh-install drills for the documented deployment paths.

These tests pin the behaviour the deployment manual relies on: the legacy
data-directory fallback, the explicit configuration rejections, the
``memora db upgrade`` drill on an empty database and the independence of two
separate fresh installations.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from memora.infrastructure.deployment import (
    Deployment,
    configure,
    data_root,
    load_config,
)

INITIAL_PROJECT_NAME = "个人知识库"
PASSWORD = "{{SECRET_drill9k4m2x}}"
SECRET = "{{SECRET_drill5t8n1w}}"
PROJECTS = "/api/workspace/projects"


def _clean_env() -> dict[str, str]:
    """The interpreter environment without any platform overrides."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MEMORA_", "BMP_"))
    }


def _drill_env(
    root: Path, *, secret: str | None = SECRET, database: bool = True
) -> dict[str, str]:
    env = _clean_env()
    env.update(
        MEMORA_DATA_DIR=str(root),
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"),
        PYTHONUTF8="1",
    )
    if database:
        env["MEMORA_DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}"
        )
    if secret:
        env["MEMORA_SECRET_KEY"] = secret
    return env


def _deployment_document() -> str:
    return Deployment(
        secret="s" * 48, database_url=None, admin_id=str(uuid4())
    ).model_dump_json()


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text("utf-8"))


class DataRootFallbackTests(unittest.TestCase):
    """A recreated container must keep serving an existing installation."""

    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        for key in ("MEMORA_DATA_DIR", "BMP_DATA_DIR"):
            os.environ.pop(key, None)
        self.addCleanup(os.chdir, os.getcwd())

    def test_empty_new_root_falls_back_to_installed_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "legacy"
            new = root / "new"
            legacy.mkdir()
            new.mkdir()
            (legacy / "deployment.json").write_text("{}", encoding="utf-8")
            os.environ["MEMORA_DATA_DIR"] = str(new)
            with patch(
                "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY", legacy
            ):
                self.assertEqual(data_root(), legacy.resolve())

    def test_legacy_platform_database_also_counts_as_installation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "legacy"
            new = root / "new"
            legacy.mkdir()
            new.mkdir()
            (legacy / "platform.db").touch()
            os.environ["MEMORA_DATA_DIR"] = str(new)
            with patch(
                "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY", legacy
            ):
                self.assertEqual(data_root(), legacy.resolve())

    def test_new_root_with_installation_wins_over_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "legacy"
            new = root / "new"
            legacy.mkdir()
            new.mkdir()
            (legacy / "platform.db").touch()
            (new / "deployment.json").write_text("{}", encoding="utf-8")
            os.environ["MEMORA_DATA_DIR"] = str(new)
            with patch(
                "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY", legacy
            ):
                self.assertEqual(data_root(), new.resolve())

    def test_legacy_without_installation_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "legacy"
            new = root / "new"
            legacy.mkdir()
            new.mkdir()
            (legacy / "unrelated.txt").write_text("x", encoding="utf-8")
            os.environ["MEMORA_DATA_DIR"] = str(new)
            with patch(
                "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY", legacy
            ):
                self.assertEqual(data_root(), new.resolve())

    def test_missing_legacy_directory_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            new = root / "new"
            new.mkdir()
            os.environ["MEMORA_DATA_DIR"] = str(new)
            with patch(
                "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY",
                root / "legacy",
            ):
                self.assertEqual(data_root(), new.resolve())

    def test_unconfigured_default_resolves_relative_to_working_directory(self) -> None:
        """Without MEMORA_DATA_DIR the fallback still finds the old volume."""
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            legacy = Path(temporary) / "legacy"
            legacy.mkdir()
            (legacy / "platform.db").touch()
            os.chdir(temporary)
            try:
                with patch(
                    "memora.infrastructure.deployment.LEGACY_DATA_DIRECTORY", legacy
                ):
                    self.assertEqual(data_root(), legacy.resolve())
            finally:
                os.chdir(original)

    def test_legacy_prefix_environment_is_honoured(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            os.environ["BMP_DATA_DIR"] = str(root)
            self.assertEqual(data_root(), root.resolve())


class ConfigureRejectionTests(unittest.TestCase):
    """The documented rejections for mixed or partial deployments."""

    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        for key in (
            "MEMORA_SECRET_KEY",
            "MEMORA_DATABASE_URL",
            "MEMORA_ENGINE_MODE",
            "BMP_SECRET_KEY",
            "BMP_DATABASE_URL",
            "BMP_ENGINE_MODE",
        ):
            os.environ.pop(key, None)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _with_deployment_file(self) -> None:
        (self.root / "deployment.json").write_text(
            _deployment_document(), encoding="utf-8"
        )

    def test_wizard_file_rejects_deployment_overrides(self) -> None:
        self._with_deployment_file()
        for name in ("SECRET_KEY", "DATABASE_URL"):
            os.environ["MEMORA_" + name] = "explicit-value"
            with self.assertRaisesRegex(
                RuntimeError, "Do not mix wizard credentials with deployment overrides"
            ):
                load_config(self.root)
            os.environ.pop("MEMORA_" + name)
        os.environ["MEMORA_ENGINE_MODE"] = "shared"
        with self.assertRaisesRegex(
            RuntimeError, "Do not mix wizard credentials with deployment overrides"
        ):
            load_config(self.root)

    def test_overrides_without_secret_are_rejected(self) -> None:
        os.environ["MEMORA_DATABASE_URL"] = "sqlite+aiosqlite:///memory.db"
        with self.assertRaisesRegex(
            RuntimeError, "Existing deployment requires MEMORA_SECRET_KEY"
        ):
            load_config(self.root)
        os.environ.pop("MEMORA_DATABASE_URL")
        os.environ["MEMORA_ENGINE_MODE"] = "isolated"
        with self.assertRaisesRegex(
            RuntimeError, "Existing deployment requires MEMORA_SECRET_KEY"
        ):
            load_config(self.root)

    def test_invalid_engine_mode_is_rejected(self) -> None:
        os.environ["MEMORA_SECRET_KEY"] = SECRET
        os.environ["MEMORA_ENGINE_MODE"] = "neither"
        with self.assertRaisesRegex(ValueError, "Invalid MEMORA_ENGINE_MODE"):
            load_config(self.root)

    def test_explicit_secret_defaults_to_an_isolated_engine(self) -> None:
        os.environ["MEMORA_SECRET_KEY"] = SECRET
        config = load_config(self.root)
        self.assertIsNotNone(config)
        self.assertFalse(config.shared)
        self.assertEqual(
            config.database_url,
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}",
        )

    def test_shared_mode_is_selected_explicitly(self) -> None:
        os.environ["MEMORA_SECRET_KEY"] = SECRET
        os.environ["MEMORA_ENGINE_MODE"] = "shared"
        self.assertTrue(load_config(self.root).shared)

    def test_non_empty_directory_requires_setup_or_restore(self) -> None:
        (self.root / "stray.txt").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(
            RuntimeError,
            "Data directory is not empty. Restore the deployment configuration.",
        ):
            configure(self.root)

    def test_wizard_setup_code_is_created_once(self) -> None:
        self.assertIsNone(configure(self.root))
        code = self.root / "setup.code"
        self.assertTrue(code.is_file())
        first = code.read_text("utf8")
        self.assertIsNone(configure(self.root))
        self.assertEqual(code.read_text("utf8"), first)

    def test_saved_deployment_is_used_without_overrides(self) -> None:
        self._with_deployment_file()
        config = load_config(self.root)
        self.assertIsNotNone(config)
        self.assertTrue(config.shared)
        # The file records no database, so the platform default applies.
        self.assertEqual(
            config.database_url,
            f"sqlite+aiosqlite:///{(self.root / 'platform.db').as_posix()}",
        )
        self.assertEqual(config.secret, "s" * 48)
        self.assertEqual(configure(self.root), config)


class ExplicitIsolatedDrillTests(unittest.TestCase):
    """The documented explicit-configuration drill, run in clean interpreters."""

    def setUp(self) -> None:
        # Discovery order is not under our control and earlier modules set
        # MEMORA_* variables at import time, so scrub them before the
        # parent-process configure() calls below. The subprocesses already
        # receive a scrubbed environment from the helpers.
        self.enterContext(patch.dict(os.environ))
        for key in (
            "MEMORA_SECRET_KEY",
            "MEMORA_DATABASE_URL",
            "MEMORA_ENGINE_MODE",
            "MEMORA_DATA_DIR",
            "BMP_SECRET_KEY",
            "BMP_DATABASE_URL",
            "BMP_ENGINE_MODE",
            "BMP_DATA_DIR",
        ):
            os.environ.pop(key, None)

    def _cli(self, root: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "memora.cli", "db", "upgrade"],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def _phase(self, root: Path, phase: str) -> None:
        subprocess.run(
            [sys.executable, __file__, phase, str(root)],
            env=_drill_env(root),
            check=True,
            timeout=300,
        )

    def _drill(self, root: Path) -> None:
        result = self._cli(root, _drill_env(root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((root / "platform.db").is_file())
        # An explicit configuration never writes the wizard's private files.
        self.assertFalse((root / "deployment.json").exists())
        self.assertFalse((root / "setup.code").exists())
        self._phase(root, "explicit")

    def test_explicit_configuration_drill(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            self._drill(Path(temporary))

    def test_second_install_creates_an_independent_identity(self) -> None:
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as first,
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as second,
        ):
            self._drill(Path(first))
            self._drill(Path(second))
            first_state = _read_json(Path(first) / "fixture.json")
            second_state = _read_json(Path(second) / "fixture.json")
        self.assertNotEqual(first_state["admin"]["id"], second_state["admin"]["id"])
        self.assertNotEqual(first_state["member"]["id"], second_state["member"]["id"])
        self.assertEqual(
            set(first_state["project_ids"]) & set(second_state["project_ids"]), set()
        )

    def test_wizard_handoff_reports_browser_setup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self._cli(root, _drill_env(root, secret=None, database=False))
            self.assertEqual(result.returncode, 2)
            self.assertIn(
                "Open the platform in a browser to initialize a new installation.",
                result.stderr,
            )
            self.assertTrue((root / "setup.code").is_file())
            self.assertFalse((root / "deployment.json").exists())
            self.assertIsNone(configure(root))

    def _wizard_phase(self, root: Path) -> None:
        subprocess.run(
            [sys.executable, __file__, "wizard", str(root)],
            env=_clean_env()
            | {
                "MEMORA_DATA_DIR": str(root),
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend"),
                "PYTHONUTF8": "1",
            },
            check=True,
            timeout=300,
        )

    def test_wizard_drill_for_admin_and_second_account(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            configure(root)
            self._wizard_phase(root)
            state = _read_json(root / "fixture.json")
        self.assertNotEqual(state["admin"]["id"], state["member"]["id"])


def _explicit_phase(root: Path) -> None:
    """Register two accounts on an explicitly configured empty installation."""
    import asyncio

    from fastapi.testclient import TestClient
    from memora.app import app
    from memora.infrastructure.db.session import DATA_ROOT, upgrade_database
    from memora.settings import CONFIG

    check = unittest.TestCase()
    check.assertEqual(DATA_ROOT, root.resolve())
    check.assertIsNotNone(CONFIG)
    check.assertFalse(CONFIG.shared)
    asyncio.run(upgrade_database())

    fixtures: dict[str, object] = {}
    rows: list = []
    with TestClient(app) as client:
        for key, email in (
            ("admin", "drill-admin@example.org"),
            ("member", "drill-member@example.org"),
        ):
            registered = client.post(
                "/api/register",
                json={"email": email, "password": PASSWORD},
            )
            check.assertEqual(registered.status_code, 200, registered.text)
            headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
            profile = client.get("/api/me", headers=headers)
            check.assertEqual(profile.status_code, 200, profile.text)
            user = profile.json()
            check.assertEqual(user["is_admin"], key == "admin")
            projects = client.get(PROJECTS, headers=headers).json()
            check.assertEqual(len(projects), 1, projects)
            check.assertTrue(projects[0]["is_default"])

            home = root / "users" / user["id"]
            check.assertEqual(
                {item.name for item in home.iterdir()}, {"config", "project"}
            )
            initial = (home / "project" / INITIAL_PROJECT_NAME).resolve()
            check.assertTrue(initial.is_dir())
            check.assertFalse((home / "notes").exists())
            check.assertFalse((home / "projects").exists())
            config = json.loads(
                (home / "config" / "basic-memory" / "config.json").read_text("utf-8")
            )
            check.assertEqual(
                Path(config["projects"]["main"]["path"]).resolve(), initial
            )
            fixtures[key] = {"id": user["id"], "project_id": projects[0]["id"]}

        check.assertNotEqual(fixtures["admin"]["id"], fixtures["member"]["id"])

        with closing(sqlite3.connect(root / "platform.db")) as database:
            admins = database.execute(
                "SELECT count(*) FROM user_account WHERE is_admin"
            ).fetchone()[0]
            check.assertEqual(admins, 1)
            rows = database.execute(
                "SELECT id, name, memory_project_name, directory_name, "
                "directory_key, is_default, state, visibility FROM project"
            ).fetchall()
    check.assertEqual(len(rows), 2)
    for row in rows:
        check.assertEqual(row[1], INITIAL_PROJECT_NAME)
        check.assertEqual(row[2], "main")
        check.assertEqual(row[3], INITIAL_PROJECT_NAME)
        check.assertEqual(row[6], "active")
        check.assertEqual(row[7], "user_private")
        check.assertTrue(row[5])

    fixtures["project_ids"] = [str(row[0]) for row in rows]
    _write_json(root / "fixture.json", fixtures)


def _wizard_phase(root: Path) -> None:
    """Initialize through the wizard, then verify both accounts' layout."""
    import time

    from fastapi.testclient import TestClient
    from memora.api.bootstrap import bootstrap_app

    data = {
        "email": "wizard-admin@example.org",
        "password": PASSWORD,
        "model": "zh",
        "rerank": False,
    }
    check = unittest.TestCase()
    app = bootstrap_app(root, "0.0.0.0", lambda: None)
    with TestClient(app) as client:
        check.assertEqual(client.post("/api/register", json=data).status_code, 404)
        submitted = client.post(
            "/api/bootstrap",
            headers={
                "Origin": "http://testserver",
                "X-Setup-Code": (root / "setup.code").read_text("utf8"),
            },
            json=data,
        )
        check.assertEqual(submitted.status_code, 202, submitted.text)
        for _ in range(150):
            state = client.get("/api/bootstrap")
            if state.json()["status"] != "running":
                break
            time.sleep(0.04)
        check.assertEqual(state.json()["status"], "starting", state.text)
    del app

    # The management app imports its configuration, which only exists now.
    from memora.app import app as management_app

    fixtures: dict[str, object] = {}
    with TestClient(management_app) as client:
        for key, email in (
            ("admin", "wizard-admin@example.org"),
            ("member", "wizard-member@example.org"),
        ):
            # The wizard already created the admin; only the member registers.
            action = "login" if key == "admin" else "register"
            registered = client.post(
                "/api/" + action,
                json={"email": email, "password": PASSWORD},
            )
            check.assertEqual(registered.status_code, 200, registered.text)
            headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
            me = client.get("/api/me", headers=headers).json()
            check.assertEqual(me["is_admin"], key == "admin")
            # The wizard defaulted to the shared engine.
            check.assertTrue(me["shared_engine"])
            projects = client.get(PROJECTS, headers=headers).json()
            check.assertEqual(len(projects), 1, projects)

            home = root / "users" / me["id"]
            check.assertEqual(
                {item.name for item in home.iterdir()}, {"config", "project"}
            )
            initial = (home / "project" / INITIAL_PROJECT_NAME).resolve()
            check.assertTrue(initial.is_dir())
            check.assertFalse((home / "notes").exists())
            check.assertFalse((home / "projects").exists())
            config = json.loads(
                (home / "config" / "basic-memory" / "config.json").read_text("utf-8")
            )
            check.assertEqual(
                Path(config["projects"]["main"]["path"]).resolve(), initial
            )
            fixtures[key] = {"id": me["id"], "project_id": projects[0]["id"]}

        check.assertNotEqual(fixtures["admin"]["id"], fixtures["member"]["id"])

    # The shared engine keeps its own empty main project next to the users.
    shared = root / "shared-engine" / "config" / "config.json"
    shared_entries = _read_json(shared)["projects"]
    check.assertEqual(
        Path(shared_entries["main"]["path"]).resolve(),
        (root / "shared-engine" / "notes").resolve(),
    )
    # In the shared engine each user's projects are published by workspace
    # scope; each user's own config keeps the initial project under "main".
    for key in ("admin", "member"):
        home = root / "users" / fixtures[key]["id"]
        own = _read_json(home / "config" / "basic-memory" / "config.json")
        check.assertEqual(
            Path(own["projects"]["main"]["path"]).resolve(),
            (home / "project" / INITIAL_PROJECT_NAME).resolve(),
        )
    _write_json(root / "fixture.json", fixtures)


if __name__ == "__main__":
    phase = sys.argv[1]
    if phase == "wizard":
        _wizard_phase(Path(sys.argv[2]))
    else:
        _explicit_phase(Path(sys.argv[2]))
