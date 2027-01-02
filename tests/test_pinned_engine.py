"""Offline tests for the pinned Basic Memory engine selection (P0)."""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from memora.infrastructure.project_storage import (
    RuntimeEnvironments,
    StoragePathViolation,
)
from memora.infrastructure.runtime import environments, packages
from pydantic import ValidationError


def _site_packages(env_root: Path) -> Path:
    if os.name == "nt":
        return env_root / "Lib" / "site-packages"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return env_root / "lib" / version / "site-packages"


def fake_environment(env_root: Path, version: str) -> Path:
    python = environments.environment_python(env_root)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    dist = _site_packages(env_root) / f"basic_memory-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        f"Name: basic-memory\nVersion: {version}\n", encoding="utf-8"
    )
    return python


class PinnedConstantTests(unittest.TestCase):
    def test_single_pinned_version_is_exported(self):
        self.assertEqual(environments.PINNED_ENGINE_VERSION, "1.1.0")
        self.assertEqual(environments.pinned_engine_version(), "1.1.0")
        self.assertEqual(packages.PINNED_ENGINE_VERSION, "1.1.0")
        self.assertEqual(packages.pinned_engine_version(), "1.1.0")

    def test_dockerfile_builds_the_same_pinned_engine_version(self):
        root = Path(__file__).resolve().parents[1]
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
        match = re.search(
            r"^ARG\s+BASIC_MEMORY_VERSION=([0-9]+\.[0-9]+\.[0-9]+)\s*$",
            dockerfile,
            re.MULTILINE,
        )
        self.assertIsNotNone(match, "Dockerfile must declare the pinned BM version")
        assert match is not None
        self.assertEqual(match.group(1), environments.PINNED_ENGINE_VERSION)
        self.assertIn("MEMORA_BUNDLED_ENGINE_DIR=/opt/memora-engine", dockerfile)
        self.assertIn("basic-memory==${BASIC_MEMORY_VERSION}", dockerfile)
        self.assertIn("chmod -R a+rX /app", dockerfile)

    def test_pip_cache_directory_is_managed_under_data_root(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        layout = RuntimeEnvironments.for_root(root)
        cache = layout.ensure_pip_cache_dir()
        self.assertEqual(cache, root / "pip-cache")
        self.assertTrue(cache.is_dir())
        if os.name != "nt":
            root2 = Path(folder.name).resolve() / "linked"
            root2.mkdir()
            outside = Path(folder.name).resolve() / "outside"
            outside.mkdir()
            layout2 = RuntimeEnvironments.for_root(root2)
            # Replacing the managed cache with a link must be refused.
            (root2 / "pip-cache").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(StoragePathViolation):
                layout2.ensure_pip_cache_dir()


class RuntimePointerCompatibilityTests(unittest.TestCase):
    def _old_bytes(self, environment_id: str) -> bytes:
        return json.dumps(
            {
                "schema_version": 1,
                "environment_id": environment_id,
                "version": "1.1.0",
                "verified_at": "2026-01-01T00:00:00Z",
            }
        ).encode()

    def test_old_pointer_json_defaults_to_managed_source(self):
        pointer = environments.RuntimePointer.model_validate_json(
            self._old_bytes(str(uuid4()))
        )
        self.assertEqual(pointer.source, "managed")
        self.assertIsNotNone(pointer.environment_id)

    def test_new_managed_and_bundled_pointers_validate(self):
        managed = environments.new_pointer(str(uuid4()), "1.1.0")
        self.assertEqual(managed.source, "managed")
        dumped = json.loads(managed.model_dump_json())
        self.assertEqual(
            environments.RuntimePointer.model_validate(dumped).source, "managed"
        )
        bundled = environments.new_bundled_pointer("1.1.0")
        self.assertEqual(bundled.source, "bundled")
        self.assertIsNone(bundled.environment_id)
        dumped_bundled = json.loads(bundled.model_dump_json())
        self.assertEqual(dumped_bundled["source"], "bundled")
        self.assertIsNone(dumped_bundled["environment_id"])

    def test_illegal_pointer_combinations_are_rejected(self):
        base = {
            "schema_version": 1,
            "version": "1.1.0",
            "verified_at": "2026-01-01T00:00:00Z",
        }
        for payload in (
            {**base, "source": "managed"},
            {**base, "source": "managed", "environment_id": "not-a-uuid"},
            {**base, "source": "bundled", "environment_id": str(uuid4())},
            {**base, "source": "other", "environment_id": str(uuid4())},
            {**base, "source": "bundled", "environment_id": None, "extra": 1},
            {**base, "schema_version": 2, "source": "bundled"},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                environments.RuntimePointer.model_validate(payload)


class BundledEnvironmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "data"
        self.root.mkdir()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        self.bundled = self.base / "bundled-engine"
        fake_environment(self.bundled, "1.1.0")

    def _patched(self, value: str | None):
        env = dict(os.environ)
        env.pop("MEMORA_BUNDLED_ENGINE_DIR", None)
        env.pop("BMP_BUNDLED_ENGINE_DIR", None)
        if value is not None:
            env["MEMORA_BUNDLED_ENGINE_DIR"] = value
        return patch.dict(os.environ, env, clear=True)

    def test_unset_returns_none(self):
        with self._patched(None):
            self.assertIsNone(environments.bundled_environment(self.root))

    def test_valid_bundled_environment_is_resolved(self):
        with self._patched(str(self.bundled)):
            selection = environments.bundled_environment(self.root)
        self.assertIsNotNone(selection)
        assert selection is not None
        self.assertTrue(selection.bundled)
        self.assertFalse(selection.legacy)
        self.assertEqual(selection.version, "1.1.0")
        self.assertEqual(selection.root, self.bundled.resolve())
        self.assertIsNone(selection.environment_id)

    def test_relative_missing_or_file_paths_are_rejected(self):
        bogus = self.base / "not-a-dir"
        bogus.write_text("x", encoding="utf-8")
        for value in ("relative/engine", str(self.base / "missing"), str(bogus)):
            with self.subTest(value=value), self._patched(value):
                self.assertIsNone(environments.bundled_environment(self.root))

    def test_bundled_inside_user_data_is_rejected(self):
        users = self.root / "users"
        users.mkdir()
        inside = users / "engine"
        fake_environment(inside, "1.1.0")
        with self._patched(str(inside)):
            self.assertIsNone(environments.bundled_environment(self.root))

    def test_missing_interpreter_or_version_is_rejected(self):
        no_python = self.base / "no-python"
        _site_packages(no_python).mkdir(parents=True)
        with self._patched(str(no_python)):
            self.assertIsNone(environments.bundled_environment(self.root))
        no_version = self.base / "no-version"
        python = environments.environment_python(no_version)
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        with self._patched(str(no_version)):
            self.assertIsNone(environments.bundled_environment(self.root))

    def test_linked_root_or_interpreter_directory_is_rejected(self):
        if os.name == "nt":
            self.skipTest("Creating links needs extra privileges on Windows")
        linked = self.base / "linked-engine"
        linked.symlink_to(self.bundled, target_is_directory=True)
        with self._patched(str(linked)):
            self.assertIsNone(environments.bundled_environment(self.root))
        env_root = self.base / "linked-bin"
        env_root.mkdir()
        outside = self.base / "outside-bin"
        outside.mkdir()
        (outside / "python").write_text("", encoding="utf-8")
        (env_root / "bin").symlink_to(outside, target_is_directory=True)
        with self._patched(str(env_root)):
            self.assertIsNone(environments.bundled_environment(self.root))


class PointerResolutionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "data"
        self.root.mkdir()
        self.layout = RuntimeEnvironments.for_root(self.root)
        self.layout.ensure_environments_root()
        self.bundled = self.base / "bundled-engine"

    def _env(self, value: str | None):
        env = dict(os.environ)
        env.pop("MEMORA_BUNDLED_ENGINE_DIR", None)
        env.pop("BMP_BUNDLED_ENGINE_DIR", None)
        if value is not None:
            env["MEMORA_BUNDLED_ENGINE_DIR"] = value
        return patch.dict(os.environ, env, clear=True)

    def _write_pointer(self, pointer: environments.RuntimePointer) -> None:
        self.layout.pointer_file.write_text(pointer.model_dump_json(), encoding="utf-8")

    def test_legacy_environment_wins_when_no_pointer_exists(self):
        fake_environment(self.layout.legacy_root, "1.0.0")
        fake_environment(self.bundled, "1.1.0")
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertTrue(selection.legacy)
        self.assertFalse(selection.bundled)
        self.assertEqual(status["status"], "legacy")
        self.assertFalse(status["bundled"])
        self.assertTrue(status["sync_required"])

    def test_bundled_is_selected_when_no_legacy_or_pointer_exists(self):
        fake_environment(self.bundled, "1.1.0")
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertFalse(selection.legacy)
        self.assertTrue(selection.bundled)
        self.assertEqual(selection.version, "1.1.0")
        self.assertEqual(status["status"], "bundled")
        self.assertTrue(status["bundled"])
        self.assertEqual(status["version"], "1.1.0")
        self.assertEqual(status["pinned_version"], "1.1.0")
        self.assertFalse(status["sync_required"])

    def test_bundled_with_newer_unpinned_version_is_not_selected_without_pointer(self):
        fake_environment(self.bundled, "2.0.0")
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertTrue(selection.legacy)
        self.assertFalse(selection.python.is_file())
        self.assertEqual(status["status"], "missing")
        self.assertTrue(status["sync_required"])

    def test_older_bundled_engine_stays_active_for_in_place_wheel_upgrade(self):
        fake_environment(self.bundled, "1.0.0")
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertFalse(selection.legacy)
        self.assertTrue(selection.bundled)
        self.assertEqual(selection.version, "1.0.0")
        self.assertEqual(status["status"], "bundled")
        self.assertEqual(status["version"], "1.0.0")
        self.assertTrue(status["sync_required"])

    def test_managed_pointer_still_selects_only_its_environment(self):
        environment_id = str(uuid4())
        python = fake_environment(self.layout.environment_root(environment_id), "1.0.0")
        fake_environment(self.bundled, "1.1.0")
        self._write_pointer(environments.new_pointer(environment_id, "1.0.0"))
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertEqual(selection.python, python)
        self.assertFalse(selection.bundled)
        self.assertEqual(status["status"], "active")
        self.assertFalse(status["bundled"])
        self.assertEqual(status["version"], "1.0.0")
        self.assertTrue(status["sync_required"])

    def test_managed_pointer_version_mismatch_is_invalid(self):
        environment_id = str(uuid4())
        fake_environment(self.layout.environment_root(environment_id), "1.0.0")
        self.layout.pointer_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "environment_id": environment_id,
                    "version": "1.1.0",
                    "verified_at": "2026-01-01T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(environments.RuntimeSelectionInvalid):
            environments.read_pointer(self.root)
        status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "invalid_pointer")

    def test_bundled_pointer_resolves_to_upgraded_image_matching_pin(self):
        fake_environment(self.bundled, "1.2.0")
        self._write_pointer(environments.new_bundled_pointer("1.1.0"))
        with (
            self._env(str(self.bundled)),
            patch.object(environments, "PINNED_ENGINE_VERSION", "1.2.0"),
        ):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertTrue(selection.bundled)
        self.assertEqual(selection.version, "1.2.0")
        self.assertEqual(status["status"], "bundled")
        self.assertEqual(status["version"], "1.2.0")
        self.assertFalse(status["sync_required"])

    def test_bundled_pointer_rejects_unpinned_higher_bundled_version(self):
        fake_environment(self.bundled, "1.2.0")
        self._write_pointer(environments.new_bundled_pointer("1.1.0"))
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertFalse(selection.bundled)
        self.assertFalse(selection.python.is_file())
        self.assertEqual(status["status"], "missing")
        self.assertTrue(status["sync_required"])

    def test_bundled_pointer_follows_new_image_without_rewriting_pointer(self):
        # Old image wrote a bundled pointer for 1.0.0; the new image bundles the
        # pinned 1.1.0. The pointer stays untouched and active resolves 1.1.0.
        fake_environment(self.bundled, "1.1.0")
        self._write_pointer(environments.new_bundled_pointer("1.0.0"))
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
            pointer = environments.read_pointer(self.root)
        self.assertTrue(selection.bundled)
        self.assertEqual(selection.version, "1.1.0")
        self.assertEqual(status["status"], "bundled")
        self.assertEqual(status["version"], "1.1.0")
        self.assertFalse(status["sync_required"])
        assert pointer is not None
        self.assertEqual(pointer.version, "1.0.0")
        self.assertEqual(status["pointer_version"], "1.0.0")

    def test_higher_bundled_pointer_with_lower_or_missing_image_is_incompatible(self):
        for has_image in (True, False):
            with self.subTest(has_image=has_image):
                if has_image:
                    fake_environment(self.bundled, "1.1.0")
                else:
                    if self.bundled.exists():
                        shutil.rmtree(self.bundled)
                self._write_pointer(environments.new_bundled_pointer("1.2.0"))
                with self._env(str(self.bundled)):
                    selection = environments.active_environment(self.root)
                    status = environments.environment_status(self.root)
                self.assertFalse(selection.bundled)
                self.assertFalse(selection.python.is_file())
                self.assertEqual(status["status"], "missing")
                self.assertEqual(status["pointer_version"], "1.2.0")
                self.assertIsNone(status["version"])
                self.assertTrue(status["version_incompatible"])
                self.assertFalse(status["sync_required"])
                self.assertIn("高于平台锁定版本", str(status["warning"]))
                pointer = environments.read_pointer(self.root)
                assert pointer is not None
                self.assertEqual(pointer.version, "1.2.0")

    def test_missing_bundled_pointer_at_or_below_pin_remains_recoverable(self):
        self._write_pointer(environments.new_bundled_pointer("1.0.0"))
        with self._env(str(self.bundled)):
            status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "missing")
        self.assertEqual(status["pointer_version"], "1.0.0")
        self.assertFalse(status["version_incompatible"])
        self.assertTrue(status["sync_required"])

    def test_bundled_pointer_with_missing_environment_reports_missing(self):
        self._write_pointer(environments.new_bundled_pointer("1.1.0"))
        with self._env(str(self.bundled)):
            selection = environments.active_environment(self.root)
            status = environments.environment_status(self.root)
        self.assertFalse(selection.python.is_file())
        self.assertEqual(status["status"], "missing")
        self.assertFalse(status["bundled"])
        self.assertFalse(status["installed"])
        self.assertTrue(status["sync_required"])
        self.assertNotEqual(status["status"], "invalid_pointer")

    def test_bundled_pointer_with_older_bundled_environment_reports_missing(self):
        fake_environment(self.bundled, "1.0.0")
        self._write_pointer(environments.new_bundled_pointer("1.1.0"))
        with self._env(str(self.bundled)):
            status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "missing")

    def test_invalid_pointer_status_includes_pinned_fields(self):
        self.layout.pointer_file.write_text("{", encoding="utf-8")
        status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "invalid_pointer")
        self.assertFalse(status["bundled"])
        self.assertEqual(status["pinned_version"], "1.1.0")
        self.assertFalse(status["sync_required"])

    def test_higher_active_version_reports_incompatible_without_sync(self):
        environment_id = str(uuid4())
        fake_environment(self.layout.environment_root(environment_id), "2.0.0")
        self._write_pointer(environments.new_pointer(environment_id, "2.0.0"))
        status = environments.environment_status(self.root)
        self.assertEqual(status["status"], "active")
        self.assertEqual(status["version"], "2.0.0")
        self.assertTrue(status["version_incompatible"])
        self.assertFalse(status["sync_required"])
        self.assertIn("高于平台锁定版本", str(status["warning"]))

    def test_bundled_pointer_can_be_written_atomically(self):
        fake_environment(self.bundled, "1.1.0")
        with self._env(str(self.bundled)):
            environments.write_pointer(
                self.root, environments.new_bundled_pointer("1.1.0")
            )
            pointer = environments.read_pointer(self.root)
            selection = environments.active_environment(self.root)
        self.assertIsNotNone(pointer)
        assert pointer is not None
        self.assertEqual(pointer.source, "bundled")
        self.assertTrue(selection.bundled)
        self.assertNotIn(str(self.root), self.layout.pointer_file.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
