"""Shared private memory use cases for REST and MCP."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import httpx

from basic_memory_platform.application.agents import AgentService
from basic_memory_platform.application.projects import (
    ProjectRegistryUnavailable,
    ProjectStorageMissing,
)
from basic_memory_platform.domain.agents import ActorContext, AgentAction
from basic_memory_platform.infrastructure.notes.adapter import BasicMemoryAdapter
from basic_memory_platform.infrastructure.notes.filesystem import markdown_files


class IndexUnavailable(Exception):
    pass


@dataclass(frozen=True)
class AgentMemory:
    agents: AgentService
    actor: ActorContext

    async def discover(self) -> list[dict[str, str]]:
        _, project = await self.agents.authorize(self.actor, None, AgentAction.LIST)
        return [
            {"id": project.id, "name": project.name, "visibility": project.visibility}
        ]

    @asynccontextmanager
    async def scope(
        self, project_id: str, action: AgentAction
    ) -> AsyncIterator[BasicMemoryAdapter]:
        workspace, project = await self.agents.authorize(self.actor, project_id, action)
        root = await self.agents.projects.project_root(workspace, project)
        if not await asyncio.to_thread(root.is_dir):
            raise ProjectStorageMissing
        result = "failed"
        try:
            yield BasicMemoryAdapter(
                root, Path(workspace.data_dir) / "history" / project.id
            )
            result = "success"
        finally:
            if action in {AgentAction.CREATE, AgentAction.UPDATE, AgentAction.DELETE}:
                await self.agents.audit(self.actor, project, action, result)

    async def notes(self, project_id: str) -> list[dict[str, str]]:
        async with self.scope(project_id, AgentAction.LIST) as store:
            return await asyncio.to_thread(store.previews)

    async def search(
        self, project_id: str, q: str, mode: Literal["local", "indexed"] = "local"
    ) -> list[dict[str, str]]:
        if mode == "local":
            async with self.scope(project_id, AgentAction.SEARCH) as store:
                return await asyncio.to_thread(store.previews, q)
        workspace, project = await self.agents.authorize(
            self.actor, project_id, AgentAction.SEARCH
        )
        projects = self.agents.projects
        root = await projects.project_root(workspace, project)
        external = project.memory_project_id
        if not external or external != await projects.resolve_memory_id(
            workspace, project
        ):
            raise ProjectRegistryUnavailable
        try:
            url = await projects.runtime_url(workspace)
            return await BasicMemoryAdapter(
                root, Path(workspace.data_dir) / "history" / project.id
            ).indexed(url, external, q)
        except (
            ProjectRegistryUnavailable,
            httpx.HTTPError,
            ValueError,
            OSError,
        ) as error:
            raise IndexUnavailable from error

    async def graph(self, project_id: str) -> dict[str, list[dict[str, object]]]:
        async with self.scope(project_id, AgentAction.GRAPH) as store:
            return await store.graph()

    async def read(self, project_id: str, path: str) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.READ) as store:
            return asdict(await markdown_files.read(store.root, path))

    async def create(self, project_id: str, path: str, content: str) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.CREATE) as store:
            return asdict(await markdown_files.create(store.root, path, content))

    async def update(
        self, project_id: str, path: str, content: str, expected_sha256: str
    ) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.UPDATE) as store:
            return asdict(
                await markdown_files.update(
                    store.root, path, content, expected_sha256, history=store.history
                )
            )

    async def delete(self, project_id: str, path: str, expected_sha256: str) -> None:
        async with self.scope(project_id, AgentAction.DELETE) as store:
            await markdown_files.delete(store.root, path, expected_sha256)

    async def export(self, project_id: str, path: str) -> bytes:
        async with self.scope(project_id, AgentAction.EXPORT) as store:
            return (await markdown_files.read(store.root, path)).content.encode()

    async def attachment(self, project_id: str, path: str) -> bytes:
        async with self.scope(project_id, AgentAction.ATTACHMENT) as store:
            return await asyncio.to_thread(markdown_files.attachment, store.root, path)
