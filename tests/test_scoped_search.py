"""Isolate the upstream HTTP boundary. Real engine coverage lives in test_app."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from memora.infrastructure.notes.adapter import (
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


class IndexedSearchMappingTests(unittest.IsolatedAsyncioTestCase):
    """A stale mapping or an inconsistent numbering refuses the whole request."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project_root = self.root / "project"
        self.project_root.mkdir()
        (self.project_root / "note.md").write_text("body", encoding="utf-8")
        self.external_id = str(uuid4())
        self.database = self.root / "memory.db"
        database = sqlite3.connect(self.database)
        database.executescript(
            "CREATE TABLE project (id INTEGER PRIMARY KEY, external_id TEXT, path TEXT);"
            f"INSERT INTO project VALUES (1, '{self.external_id}', "
            f"'{self.project_root.as_posix()}');"
        )
        database.close()

    def _registry(self):
        project = type(
            "Project",
            (),
            {"id": str(uuid4()), "memory_project_id": self.external_id},
        )()

        class _Storage:
            config_file = self.root / "config.json"
            database = self.database

        class _History:
            def __init__(self, root):
                self.root = root

            def history_dir(self, project_id):
                return self.root / "history"

        class _Registry:
            def storage(self, workspace):
                return storage

            def user_storage(self, workspace):
                return history

            async def project_root(self, workspace, item):
                return project_root_path

            async def runtime_url(self, workspace):
                return "http://localhost"

        storage = _Storage()
        history = _History(self.root)
        project_root_path = self.project_root
        registry = _Registry()
        return registry, project

    async def test_inconsistent_numbering_is_refused_as_a_mapping_problem(self):
        from memora.application.projects import ProjectRegistryUnavailable
        from memora.application.search import indexed_search

        registry, project = self._registry()
        url = "http://localhost/v2/search/"
        response = httpx.Response(
            200,
            request=httpx.Request("QUERY", url),
            json={"results": [{"file_path": "note.md", "project_id": 99}]},
        )
        with (
            patch.object(httpx.AsyncClient, "request", return_value=response),
            self.assertRaises(ProjectRegistryUnavailable),
        ):
            await indexed_search(
                registry, None, [project], "pet", "indexed", scoped=True
            )

    async def test_stale_mapping_is_refused_before_the_engine_is_called(self):
        from memora.application.projects import ProjectRegistryUnavailable
        from memora.application.search import indexed_search

        registry, project = self._registry()
        project.memory_project_id = str(uuid4())
        with patch.object(httpx.AsyncClient, "request") as request:
            with self.assertRaises(ProjectRegistryUnavailable):
                await indexed_search(
                    registry, None, [project], "pet", "indexed", scoped=True
                )
            request.assert_not_called()
