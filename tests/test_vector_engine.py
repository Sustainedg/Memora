"""Opt-in real Basic Memory + SQLite. Only the remote embedding API is a local fixture."""

import asyncio
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        dim = int(request["model"].split("-")[-1])
        data = [
            {"object": "embedding", "index": i, "embedding": [1.0] * dim}
            for i, _ in enumerate(request["input"])
        ]
        body = json.dumps(
            {
                "object": "list",
                "data": data,
                "model": request["model"],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(
    os.getenv("MEMORA_VECTOR_RUNTIME_ROOT"), "Requires isolated Basic Memory runtime"
)
class VectorEngineTest(unittest.IsolatedAsyncioTestCase):
    async def test_dimension_change_and_repair(self):
        from memora.application.embedding import (
            DimensionMismatch,
            EmbeddingService,
        )
        from memora.infrastructure.config import workspace_configs
        from memora.infrastructure.project_storage import (
            UserStorage,
            ensure_user_layout,
        )
        from memora.manager import (
            ensure_api_server,
            index_maintenance,
            stop_workspace_apis,
        )

        root = await asyncio.to_thread(
            Path(os.environ["MEMORA_VECTOR_RUNTIME_ROOT"]).resolve
        )
        total = 0
        data_root = Path(
            self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        )
        home = UserStorage.for_owner(data_root, str(uuid4()))
        ensure_user_layout(home)
        project_root = home.project_root("个人知识库")
        project_root.mkdir()
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Provider))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addAsyncCleanup(asyncio.to_thread, server.shutdown)
        self.addAsyncCleanup(stop_workspace_apis)
        await workspace_configs.initialize(
            home, project_root, {"database_backend": "sqlite"}
        )
        (project_root / "demo.md").write_text(
            "# Demo\n\nFresh fruit in a basket.", encoding="utf8"
        )
        service = EmbeddingService(root)

        def counts():
            with closing(sqlite3.connect(home.database)) as db:
                return db.execute(
                    "SELECT count(*), sum(embedding_status='ready') FROM search_vector_chunks"
                ).fetchone()

        for dim in (384, 1024):
            settings = dict(
                provider="openai",
                model=f"fixture-{dim}",
                dimensions=dim,
                api_key="local-test",
                api_base=f"http://127.0.0.1:{server.server_port}/v1",
            )
            await service.check(home, settings)
            await workspace_configs.update(
                home, {"semantic_embedding_" + k: v for k, v in settings.items()}
            )
            if dim == 1024:
                self.assertTrue((await ensure_api_server(home, root))["running"])
                await asyncio.sleep(2)
                self.assertEqual(counts(), (total, 0))
            async with index_maintenance(home):
                await service.rebuild(home, "main", dim == 384)
            total, ready = counts()
            self.assertGreater(total, 0)
            self.assertEqual(ready, total)
        with self.assertRaises(DimensionMismatch):
            await service.check(home, settings | {"dimensions": 384})
        self.assertEqual(counts(), (total, total))
