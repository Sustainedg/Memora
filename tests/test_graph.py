import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from memora.infrastructure.notes.views import workspace_graph
from memora.infrastructure.project_storage import UserStorage, ensure_user_layout

PROJECT_NAME = "个人知识库"


class WorkspaceGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_resolves_wikilinks_and_skips_external_targets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = UserStorage.for_owner(Path(temporary), str(uuid4()))
            ensure_user_layout(storage)
            notes = storage.project_root(PROJECT_NAME)
            notes.mkdir()
            nested = notes / "topics"
            nested.mkdir()
            (notes / "one.md").write_text(
                "Links [[topics/two#Part|the note]] and [[missing]]", encoding="utf-8"
            )
            (nested / "two.md").write_text("Back [[one]]", encoding="utf-8")
            graph = await workspace_graph(notes)
            self.assertEqual(len(graph["nodes"]), 2)
            self.assertEqual(
                graph["edges"],
                [
                    {"source": "one.md", "target": "topics/two.md"},
                    {"source": "topics/two.md", "target": "one.md"},
                ],
            )

    async def test_graph_does_not_follow_symlinked_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = UserStorage.for_owner(Path(temporary), str(uuid4()))
            ensure_user_layout(storage)
            notes = storage.project_root(PROJECT_NAME)
            notes.mkdir()
            outside = storage.data_root / "outside.md"
            outside.write_text("secret", encoding="utf-8")
            try:
                (notes / "linked.md").symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks are unavailable")
            self.assertEqual((await workspace_graph(notes))["nodes"], [])

    async def test_graph_ignores_unrelated_sibling_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            storage = UserStorage.for_owner(Path(temporary), str(uuid4()))
            ensure_user_layout(storage)
            notes = storage.project_root(PROJECT_NAME)
            notes.mkdir()
            (notes / "one.md").write_text("Own note", encoding="utf-8")
            other = storage.project_root("其他项目")
            other.mkdir()
            (other / "two.md").write_text("Other note", encoding="utf-8")

            graph = await workspace_graph(notes)

            self.assertEqual([node["id"] for node in graph["nodes"]], ["one.md"])
            self.assertEqual(graph["edges"], [])


if __name__ == "__main__":
    unittest.main()
