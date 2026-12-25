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
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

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


if __name__ == "__main__":
    unittest.main()
