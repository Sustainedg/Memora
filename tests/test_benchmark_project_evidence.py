"""Lightweight isolation and contract tests for scripts/benchmark_project_evidence.py."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "benchmark_project_evidence.py"
)


class BenchmarkProjectEvidenceTests(unittest.TestCase):
    def _sentinel_env(self, base: Path) -> tuple[Path, dict[str, str]]:
        sentinel = base / "sentinel-deployment"
        sentinel.mkdir()
        sentinel_db = sentinel / "platform.db"
        sentinel_db.write_bytes(b"")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("MEMORA_", "BMP_", "BASIC_MEMORY_"))
        }
        env.update(
            MEMORA_DATA_DIR=str(sentinel),
            MEMORA_DATABASE_URL=f"sqlite+aiosqlite:///{sentinel_db.as_posix()}",
            BMP_DATA_DIR=str(sentinel),
            MEMORA_SECRET_KEY=secrets.token_hex(32),
            MEMORA_AUTO_SYNC_ENGINE="0",
            PYTHONUTF8="1",
        )
        return sentinel, env

    def _run(
        self, args: list[str], env: dict[str, str], cwd: Path
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(SCRIPT), *args],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_direct_worker_is_isolated_from_inherited_deployment_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bench-iso-") as tmp:
            base = Path(tmp).resolve()
            sentinel, env = self._sentinel_env(base)
            proc = self._run(
                ["--_worker-mode", "offline", "--_worker-size", "10", "--rounds", "5"],
                env,
                base,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertEqual((sentinel / "platform.db").stat().st_size, 0)
            self.assertFalse((sentinel / "users").exists())
            self.assertFalse((base / "users").exists())
            self.assertEqual(list(sentinel.rglob("*.md")), [])

    def test_invalid_arguments_are_rejected_without_touching_sentinel(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bench-arg-") as tmp:
            base = Path(tmp).resolve()
            sentinel, env = self._sentinel_env(base)
            for bad_args in (
                ["--_worker-mode", "offline", "--_worker-size", "5", "--rounds", "1"],
                ["--_worker-mode", "invalid", "--_worker-size", "10", "--rounds", "5"],
                ["--sizes", "10", "--rounds", "3"],
            ):
                with self.subTest(args=bad_args):
                    proc = self._run(bad_args, env, base)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertEqual((sentinel / "platform.db").stat().st_size, 0)
                    self.assertFalse((sentinel / "users").exists())
                    self.assertFalse((base / "users").exists())

    def test_small_stub_run_reports_per_request_share_under_100_percent(self) -> None:
        import json

        with tempfile.TemporaryDirectory(prefix="bench-stub-") as tmp:
            base = Path(tmp).resolve()
            sentinel, env = self._sentinel_env(base)
            proc = self._run(
                [
                    "--sizes",
                    "10",
                    "--rounds",
                    "5",
                    "--modes",
                    "online_idle_stub",
                ],
                env,
                base,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            report = json.loads(proc.stdout)
            entry = report["results"][0]
            self.assertEqual(entry["notes"], 10)
            self.assertEqual(entry["note_bytes"], 4096)
            for name, workload in entry["workloads"].items():
                with self.subTest(workload=name):
                    self.assertLessEqual(workload["scan_pct_per_request"], 100.0)
                    self.assertGreater(workload["scan_pct_per_request"], 0.0)
            self.assertEqual((sentinel / "platform.db").stat().st_size, 0)
            self.assertFalse((base / "users").exists())


if __name__ == "__main__":
    unittest.main()
