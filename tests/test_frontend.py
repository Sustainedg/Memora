"""The browser must never keep a previous release of the interface."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


class FrontendCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        (root / "assets").mkdir()
        (root / "index.html").write_text("<html></html>", encoding="utf8")
        (root / "assets" / "index-abc123.js").write_text(
            "console.log(1)", encoding="utf8"
        )
        patcher = patch("memora.api.frontend.FRONTEND_DIST", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.directory.cleanup)
        app = FastAPI()
        from memora.api.frontend import router

        app.include_router(router)
        self.client = TestClient(app)

    def test_index_document_is_revalidated(self) -> None:
        for path in ("/", "/login", "/app", "/app/notes", "/admin/engine"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers["cache-control"], "no-cache", path)

    def test_hashed_bundle_is_cached_immutably(self) -> None:
        response = self.client.get("/assets/index-abc123.js")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["cache-control"], "public, max-age=31536000, immutable"
        )

    def test_unknown_bundle_is_not_found(self) -> None:
        response = self.client.get("/assets/missing.js")
        self.assertEqual(response.status_code, 404)
