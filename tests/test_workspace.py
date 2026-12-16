"""Tests for per-account, read-only workspace summaries."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from basic_memory_platform.workspace import workspace_summary


class WorkspaceSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_reports_note_disk_vector_and_preview_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / "config").mkdir()
            (home / "notes").mkdir()
            (home / "notes" / "one.md").write_text("# One\nBody", encoding="utf-8")
            database = sqlite3.connect(home / "config" / "memory.db")
            database.executescript(
                "CREATE TABLE entity (id INTEGER, content_type TEXT);"
                "INSERT INTO entity VALUES (1, 'text/markdown'), (2, 'text/plain');"
                "CREATE TABLE search_vector_chunks (id INTEGER, embedding_status TEXT);"
                "INSERT INTO search_vector_chunks VALUES (1, 'ready'), (2, 'pending');"
            )
            database.close()

            result = await workspace_summary(home)

            self.assertEqual(result["notes"], 1)
            self.assertGreater(result["storage_bytes"], 0)
            self.assertEqual(result["vectors"], {"total": 2, "ready": 1, "pending": 1})
            self.assertEqual(result["previews"][0]["path"], "one.md")

    async def test_accounts_with_separate_homes_do_not_share_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "users" / "first"
            second = root / "users" / "second"
            (first / "notes").mkdir(parents=True)
            (second / "notes").mkdir(parents=True)
            (first / "notes" / "private.md").write_text("Private", encoding="utf-8")

            first_result = await workspace_summary(first)
            second_result = await workspace_summary(second)

            self.assertEqual(len(first_result["previews"]), 1)
            self.assertEqual(second_result["previews"], [])


if __name__ == "__main__":
    unittest.main()
