"""Optional integration test against an installed upstream Basic Memory runtime."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import httpx
from memora.infrastructure.notes.views import (
    resolve_basic_memory_project_id,
    workspace_summary,
)
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout
from memora.manager import ensure_api_server, stop_workspace_apis

PROJECT_NAME = "个人知识库"
SECOND_PROJECT_NAME = "研究笔记"


def _user(data_root: Path) -> UserStorage:
    storage = UserStorage.for_owner(data_root, str(uuid4()))
    ensure_user_layout(storage)
    return storage


@unittest.skipUnless(
    os.getenv("MEMORA_TEST_RUNTIME_ROOT"),
    "Set MEMORA_TEST_RUNTIME_ROOT to a data root containing basic-memory-runtime",
)
class InstalledRuntimeTests(unittest.TestCase):
    def test_two_project_mappings_and_same_path_previews(self) -> None:
        data_root = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            storage = _user(Path(tmp))
            roots = {
                "main": storage.project_root(PROJECT_NAME),
                "research": storage.project_root(SECOND_PROJECT_NAME),
            }
            for name, root in roots.items():
                root.mkdir()
                (root / "same.md").write_text(f"# Only {name}", encoding="utf-8")
            storage.config_file.write_text(
                json.dumps(
                    {
                        "database_backend": "sqlite",
                        "default_project": "main",
                        "projects": {
                            k: {"path": str(v), "mode": "local"}
                            for k, v in roots.items()
                        },
                    }
                ),
                encoding="utf-8",
            )

            async def verify() -> None:
                try:
                    runtime = await ensure_api_server(storage, data_root)
                    self.assertTrue(runtime["running"], runtime.get("reason"))
                    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                        response = await client.post(
                            f"{runtime['url']}/v2/projects/config/sync"
                        )
                        response.raise_for_status()
                    ids = set()
                    for name, root in roots.items():
                        external = await resolve_basic_memory_project_id(storage, root)
                        self.assertTrue(external)
                        ids.add(external)
                        summary = await workspace_summary(storage, root, external)
                        self.assertEqual(summary["notes"], 1)
                        self.assertIn(
                            f"# Only {name}", summary["previews"][0]["preview"]
                        )
                    self.assertEqual(len(ids), 2)
                finally:
                    await stop_workspace_apis()

            asyncio.run(verify())

    def test_workspace_api_starts_and_serves_upstream_openapi(self) -> None:
        data_root = Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            storage = _user(Path(tmp))
            storage.config_file.write_text(
                json.dumps({"database_backend": "sqlite"}), encoding="utf-8"
            )

            async def verify() -> None:
                runtime = await ensure_api_server(storage, data_root)
                try:
                    self.assertTrue(runtime["running"], runtime.get("reason"))
                    async with httpx.AsyncClient() as client:
                        response = await client.get(f"{runtime['url']}/openapi.json")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        response.json()["info"]["title"], "Basic Memory API"
                    )
                    summary = await workspace_summary(storage)
                    self.assertEqual(summary["database_backend"], "sqlite")
                    self.assertEqual(summary["notes"], 0)
                finally:
                    await stop_workspace_apis()

            asyncio.run(verify())


if __name__ == "__main__":
    unittest.main()
