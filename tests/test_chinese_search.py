"""Opt-in acceptance against real Basic Memory, FastEmbed and isolated databases."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import httpx
from memora.infrastructure.notes.adapter import (
    BasicMemoryAdapter,
    SearchTarget,
    scoped_search,
)
from memora.infrastructure.notes.views import resolve_project_bindings
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout
from memora.manager import ensure_api_server, stop_workspace_apis


@unittest.skipUnless(
    os.getenv("MEMORA_TEST_RUNTIME_ROOT"),
    "Requires a temporary Basic Memory installation",
)
class ChineseSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite(self):
        await self.verify({"database_backend": "sqlite"})

    @unittest.skipUnless(
        os.getenv("MEMORA_TEST_VECTOR_URL"),
        "Requires disposable PostgreSQL with pgvector",
    )
    async def test_pgvector(self):
        import asyncpg

        url = os.environ["MEMORA_TEST_VECTOR_URL"]
        conn = await asyncpg.connect(
            url.replace("postgresql+asyncpg://", "postgresql://")
        )
        try:
            self.assertFalse(
                await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM pg_tables WHERE schemaname='public')"
                ),
                "Empty test database required",
            )
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await self.verify({"database_backend": "postgres", "database_url": url})
            self.assertGreater(
                await conn.fetchval(
                    "SELECT count(*) FROM search_vector_chunks WHERE embedding_status='ready'"
                ),
                0,
            )
        finally:
            await conn.close()

    async def verify(self, settings):
        runtime_root = await asyncio.to_thread(
            Path(os.environ["MEMORA_TEST_RUNTIME_ROOT"]).resolve
        )
        data_root = Path(
            self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        )
        home = UserStorage.for_owner(data_root, str(uuid4()))
        ensure_user_layout(home)
        roots = {
            name: home.project_root(name) for name in ("main", "garden", "private")
        }
        for name, root in roots.items():
            root.mkdir()
            note = (
                "番茄种植需要充足的日照和适当的浇水。"
                if name == "garden"
                else "小猫生病了，主人带它去动物医院找兽医诊治。"
            )
            (root / "same.md").write_text("# 记录\n\n" + note, encoding="utf-8")
        settings.update(
            default_project="main",
            projects={k: {"path": str(v), "mode": "local"} for k, v in roots.items()},
            semantic_embedding_model="BAAI/bge-small-zh-v1.5",
            semantic_embedding_dimensions=512,
            semantic_min_similarity=0.35,
            semantic_embedding_cache_dir=str(runtime_root / "fastembed_cache"),
        )
        home.config_file.write_text(json.dumps(settings), encoding="utf-8")
        self.addAsyncCleanup(stop_workspace_apis)
        runtime = await ensure_api_server(home, runtime_root)
        self.assertTrue(runtime["running"], runtime.get("reason"))
        url = runtime["url"]
        async with httpx.AsyncClient(trust_env=False, timeout=45) as client:
            (await client.post(url + "/v2/projects/config/sync")).raise_for_status()
        bindings = await resolve_project_bindings(home, set(roots.values()))
        self.assertEqual(len(bindings), 3)
        ids = {k: str(uuid4()) for k in roots}
        targets = {
            bindings[root][1]: SearchTarget(
                ids[name],
                bindings[root][0],
                BasicMemoryAdapter(root, home.history_root),
            )
            for name, root in roots.items()
            if name != "private"
        }
        for q, expected in [("宠物看病", "main"), ("西红柿怎么栽培", "garden")]:
            for mode in ("vector", "hybrid"):
                for _ in range(40):
                    hits = await scoped_search(url, targets, q, mode)
                    if hits and hits[0]["project_id"] == ids[expected]:
                        break
                    await asyncio.sleep(0.5)
                self.assertTrue(hits, (q, mode))
                self.assertEqual(hits[0]["project_id"], ids[expected], (q, mode))
                self.assertNotIn(ids["private"], [h["project_id"] for h in hits])
