"""Isolate the upstream HTTP boundary. Real engine coverage lives in test_app."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from basic_memory_platform.infrastructure.notes.adapter import (
    BasicMemoryAdapter,
    SearchTarget,
    scoped_search,
)


class ScopedResultTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.targets = {}
        for key in (1, 2):
            directory = root / str(key)
            directory.mkdir()
            (directory / "same.md").write_text(str(key), encoding="utf-8")
            self.targets[key] = SearchTarget(
                str(uuid4()),
                str(uuid4()),
                BasicMemoryAdapter(directory, root / "history"),
            )

    def hit(self, key):
        return dict(
            file_path="same.md",
            project_id=key,
            project_external_id=self.targets[key].external_id,
        )

    async def query(self, rows):
        url = "http://localhost/v2/search/"
        response = httpx.Response(
            200, request=httpx.Request("QUERY", url), json={"results": rows}
        )
        with patch.object(
            httpx.AsyncClient, "request", return_value=response
        ) as request:
            result = await scoped_search(
                "http://localhost", self.targets, "pet", "hybrid"
            )
            request.assert_awaited_once_with(
                "QUERY",
                url,
                json={"project_ids": [1, 2], "text": "pet", "retrieval_mode": "hybrid"},
            )
            return result

    async def test_order_and_deduplication(self):
        hits = await self.query([self.hit(2), self.hit(1), self.hit(2)])
        self.assertEqual([r["preview"] for r in hits], ["2", "1"])
        self.assertEqual(
            [r["project_id"] for r in hits],
            [self.targets[k].project_id for k in (2, 1)],
        )

    async def test_reject_unverified_results_before_reading(self):
        for invalid in [
            dict(file_path="same.md"),
            {**self.hit(1), "project_id": 2},
            {**self.hit(1), "project_id": True},
            {**self.hit(1), "project_id": 3},
        ]:
            with patch.object(BasicMemoryAdapter, "previews") as read:
                with self.assertRaises(ValueError):
                    await self.query([self.hit(1), invalid])
                read.assert_not_called()
