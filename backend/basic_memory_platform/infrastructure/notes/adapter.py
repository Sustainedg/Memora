"""Read Basic Memory project files or query a verified upstream project."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict
from uuid import UUID

import httpx

from basic_memory_platform.domain.agents import IndexMode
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
        self, url: str, external_id: str, query: str, mode: IndexMode
    ) -> list[dict[str, str]]:
        rows = await _query(
            f"{url}/v2/projects/{UUID(external_id)}/search/", query, mode
        )
        return await asyncio.to_thread(
            self.previews, paths=[row["file_path"] for row in rows]
        )


@dataclass(frozen=True)
class SearchTarget:
    project_id: str
    external_id: str
    store: BasicMemoryAdapter


class IndexHit(TypedDict):
    file_path: str
    project_id: NotRequired[int]
    project_external_id: NotRequired[str]


async def _query(
    endpoint: str, query: str, mode: IndexMode, ids: list[int] | None = None
) -> list[IndexHit]:
    payload: dict[str, object] = {
        "text": query,
        "retrieval_mode": "fts" if mode == "indexed" else mode,
    }
    if ids is not None:
        payload["project_ids"] = ids
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        response = await client.request("QUERY", endpoint, json=payload)
        response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError
    for row in data["results"]:
        if not isinstance(row, dict) or not isinstance(row.get("file_path"), str):
            raise ValueError
    return data["results"]


async def scoped_search(
    url: str, targets: dict[int, SearchTarget], query: str, mode: IndexMode
) -> list[dict[str, str]]:
    rows = await _query(f"{url}/v2/search/", query, mode, list(targets))
    ranked: dict[tuple[int, str], SearchTarget] = {}
    for row in rows:
        key = row.get("project_id")
        path = row["file_path"]
        if type(key) is not int or key not in targets or not isinstance(path, str):
            raise ValueError
        target = targets[key]
        if row.get("project_external_id") != target.external_id:
            raise ValueError
        ranked[key, path] = target

    def previews() -> list[dict[str, str]]:
        return [
            dict(hit, project_id=target.project_id)
            for (_, path), target in ranked.items()
            for hit in target.store.previews(paths=[path])
        ]

    return await asyncio.to_thread(previews)
