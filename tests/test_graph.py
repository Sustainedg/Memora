import tempfile
import unittest
from pathlib import Path

from basic_memory_platform.workspace import workspace_graph


class WorkspaceGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_resolves_wikilinks_and_skips_external_targets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            notes = home / "notes"
            notes.mkdir()
            nested = notes / "topics"
            nested.mkdir()
            (notes / "one.md").write_text(
                "Links [[topics/two#Part|the note]] and [[missing]]", encoding="utf-8"
            )
            (nested / "two.md").write_text("Back [[one]]", encoding="utf-8")
            graph = await workspace_graph(home)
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
            root = Path(temporary)
            notes = root / "notes"
            outside = root / "outside.md"
            notes.mkdir()
            outside.write_text("secret", encoding="utf-8")
            try:
                (notes / "linked.md").symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks are unavailable")
            self.assertEqual((await workspace_graph(root))["nodes"], [])


if __name__ == "__main__":
    unittest.main()
