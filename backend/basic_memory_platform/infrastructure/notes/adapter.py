"""Read Basic Memory project files or query a verified upstream project."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx

from basic_memory_platform.infrastructure.notes.filesystem import (
    NoteNotFound,
    NotePathInvalid,
    markdown_files,
)
from basic_memory_platform.infrastructure.notes.views import (
    safe_markdown_files,
    workspace_graph,
)


@dataclass(frozen=True)
class BasicMemoryAdapter:
    root: Path
    history: Path

    async def graph(self) -> dict[str, list[dict[str, object]]]:
        return await workspace_graph(self.root, self.root)

    def previews(
        self, query: str = "", paths: list[str] | None = None
    ) -> list[dict[str, str]]:
        if paths is None:
            paths = [
                p.relative_to(self.root).as_posix()
                for p in safe_markdown_files(self.root)
            ]
        matches = []
        term = query.casefold()
        for path in dict.fromkeys(paths):
            try:
                note = markdown_files.read_snapshot(self.root, path)
            except (NoteNotFound, NotePathInvalid, FileNotFoundError):
                continue
            if term in path.casefold() or term in note.content.casefold():
                matches.append(
                    {
                        "path": note.path,
                        "preview": note.content[:240],
                        "sha256": note.sha256,
                    }
                )
        return matches

    async def indexed(
        self, url: str, external_id: str, query: str
    ) -> list[dict[str, str]]:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            response = await client.request(
                "QUERY",
                f"{url}/v2/projects/{UUID(external_id)}/search/",
                json={"text": query},
            )
            response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError
        paths = [
            row["file_path"]
            for row in data["results"]
            if isinstance(row, dict) and isinstance(row.get("file_path"), str)
        ]
        return await asyncio.to_thread(self.previews, paths=paths)
