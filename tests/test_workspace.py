"""Tests for per-account, read-only workspace summaries."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from memora.infrastructure.notes.views import workspace_summary
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout

PROJECT_NAME = "个人知识库"


def _storage(root: Path) -> UserStorage:
    storage = UserStorage.for_owner(root, str(uuid4()))
    ensure_user_layout(storage)
    return storage


def _write_vectors(database_path: Path) -> None:
    database = sqlite3.connect(database_path)
    database.executescript(
        "CREATE TABLE project (id INTEGER PRIMARY KEY, external_id TEXT);"
        "INSERT INTO project VALUES (1, 'project-one');"
        "CREATE TABLE search_vector_chunks (id INTEGER, project_id INTEGER, embedding_status TEXT);"
        "INSERT INTO search_vector_chunks VALUES (1, 1, 'ready'), (2, 1, 'pending');"
    )
    database.close()


class WorkspaceSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_reports_note_disk_vector_and_preview_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            root = storage.project_root(PROJECT_NAME)
            root.mkdir()
            (root / "one.md").write_text("# One\nBody", encoding="utf-8")
            _write_vectors(storage.database)

            result = await workspace_summary(
                storage, root, memory_project_id="project-one"
            )

            self.assertEqual(result["notes"], 1)
            self.assertGreater(result["storage_bytes"], 0)
            self.assertEqual(
                result["vectors"],
                {"total": 2, "ready": 1, "pending": 1, "available": True},
            )
            self.assertEqual(result["previews"][0]["path"], "one.md")

    async def test_statistics_without_a_mapping_are_unknown_not_zero(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            root = storage.project_root(PROJECT_NAME)
            root.mkdir()
            (root / "one.md").write_text("# One\nBody", encoding="utf-8")
            _write_vectors(storage.database)

            result = await workspace_summary(storage, root)

            self.assertEqual(
                result["vectors"],
                {"total": None, "ready": None, "pending": None, "available": False},
            )

    async def test_vector_poll_reads_counts_without_scanning_notes(self) -> None:
        """The polling route skips the Markdown scan but still reports vectors."""
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            root = storage.project_root(PROJECT_NAME)
            root.mkdir()
            (root / "one.md").write_text("# One\nBody", encoding="utf-8")
            _write_vectors(storage.database)

            result = await workspace_summary(
                storage,
                root,
                memory_project_id="project-one",
                vectors_only=True,
            )

            self.assertEqual(
                result["vectors"],
                {"total": 2, "ready": 1, "pending": 1, "available": True},
            )
            self.assertIsNone(result["notes"])
            self.assertIsNone(result["storage_bytes"])

    async def test_vector_poll_without_a_mapping_is_unknown_not_zero(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            root = storage.project_root(PROJECT_NAME)
            root.mkdir()

            result = await workspace_summary(storage, root, vectors_only=True)

            self.assertEqual(
                result["vectors"],
                {"total": None, "ready": None, "pending": None, "available": False},
            )

    async def test_statistics_without_an_engine_database_are_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            root = storage.project_root(PROJECT_NAME)
            root.mkdir()

            result = await workspace_summary(
                storage, root, memory_project_id="project-one"
            )

            self.assertEqual(
                result["vectors"],
                {"total": None, "ready": None, "pending": None, "available": False},
            )

    async def test_accounts_with_separate_homes_do_not_share_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = _storage(root)
            second = _storage(root)
            first_root = first.project_root(PROJECT_NAME)
            first_root.mkdir()
            (first_root / "private.md").write_text("Private", encoding="utf-8")

            first_result = await workspace_summary(first, first_root)
            second_result = await workspace_summary(
                second, second.project_root(PROJECT_NAME)
            )

            self.assertEqual(len(first_result["previews"]), 1)
            self.assertEqual(second_result["previews"], [])

    async def test_summary_without_a_project_root_reports_no_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = _storage(Path(temporary))
            (storage.project_root(PROJECT_NAME)).mkdir()
            (storage.project_root(PROJECT_NAME) / "one.md").write_text(
                "Body", encoding="utf-8"
            )

            result = await workspace_summary(storage)

            self.assertEqual(result["notes"], 0)
            self.assertEqual(result["previews"], [])
            # No authorized project and no mapping: the statistics are unknown,
            # never a fabricated empty index.
            self.assertEqual(
                result["vectors"],
                {"total": None, "ready": None, "pending": None, "available": False},
            )


if __name__ == "__main__":
    unittest.main()
