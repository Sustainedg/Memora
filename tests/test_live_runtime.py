"""Optional integration test against an installed upstream Basic Memory runtime."""

import asyncio
import json
import os
import unittest
from pathlib import Path

import httpx

from basic_memory_platform.manager import ensure_api_server, stop_workspace_apis
from basic_memory_platform.workspace import workspace_summary


@unittest.skipUnless(
    os.getenv("BMP_TEST_RUNTIME_ROOT"),
    "Set BMP_TEST_RUNTIME_ROOT to a data root containing basic-memory-runtime",
)
class InstalledRuntimeTests(unittest.TestCase):
    def test_workspace_api_starts_and_serves_upstream_openapi(self) -> None:
        data_root = Path(os.environ["BMP_TEST_RUNTIME_ROOT"]).resolve()
        home = data_root / "integration-workspace"
        (home / "config").mkdir(parents=True, exist_ok=True)
        (home / "notes").mkdir(parents=True, exist_ok=True)
        (home / "config" / "config.json").write_text(
            json.dumps({"database_backend": "sqlite"}), encoding="utf-8"
        )

        async def verify() -> None:
            runtime = await ensure_api_server(home, data_root)
            try:
                self.assertTrue(runtime["running"], runtime.get("reason"))
                async with httpx.AsyncClient() as client:
                    response = await client.get(f"{runtime['url']}/openapi.json")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["info"]["title"], "Basic Memory API")
                summary = await workspace_summary(home)
                self.assertEqual(summary["database_backend"], "sqlite")
                self.assertEqual(summary["notes"], 0)
            finally:
                await stop_workspace_apis()

        asyncio.run(verify())


if __name__ == "__main__":
    unittest.main()
