"""Project memory use cases for REST and MCP."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path

from memora.application.agents import AgentService
from memora.application.projects import (
    ProjectRenameBlocked,
    ProjectStorageMissing,
)
from memora.application.search import indexed_search
from memora.domain.agents import (
    ActorContext,
    AgentAction,
    IndexMode,
    SearchMode,
)
from memora.infrastructure.notes import local_views
from memora.infrastructure.notes.filesystem import markdown_files


class EngineSwitchMaintenance(RuntimeError):
    """Writes are paused while a switch uses a verified recovery point."""


@dataclass(frozen=True)
class LocalNotes:
    """Read-only local Project notes without an upstream HTTP adapter."""

    root: Path
    history: Path

    async def graph(self) -> dict[str, list[dict[str, object]]]:
        return await local_views.workspace_graph(self.root)

    def previews(
        self, query: str = "", paths: list[str] | None = None
    ) -> list[dict[str, str]]:
        return local_views.note_previews(self.root, query, paths)


@dataclass(frozen=True)
class AgentMemory:
    agents: AgentService
    actor: ActorContext

    async def discover(self) -> list[dict[str, str]]:
        return await self.agents.discover(self.actor)

    @asynccontextmanager
    async def scope(
        self, project_id: str, action: AgentAction
    ) -> AsyncIterator[LocalNotes]:
        writing = action in {AgentAction.CREATE, AgentAction.UPDATE, AgentAction.DELETE}
        if (
            writing
            and self.agents.projects.engine.runtime.is_switch_maintenance_active()
        ):
            raise EngineSwitchMaintenance
        async with (
            self.agents.projects.workspace_lock(self.actor.workspace_id)
            if writing
            else nullcontext()
        ):
            workspace, selected = await self.agents.authorize(
                self.actor, project_id, action
            )
            async with self.agents.projects.project_gate(selected.id):
                workspace, project = await self.agents.authorize(
                    self.actor, selected.id, action
                )
                if await self.agents.projects.rename_task_pending(project.id):
                    raise ProjectRenameBlocked
                root = await self.agents.projects.project_root(workspace, project)
                if not await asyncio.to_thread(root.is_dir):
                    raise ProjectStorageMissing
                history = self.agents.projects.user_storage(workspace).history_dir(
                    project.id
                )
                result = "failed"
                try:
                    yield LocalNotes(root, history)
                    result = "success"
                finally:
                    if writing or project.visibility == "workspace_shared":
                        await self.agents.audit(self.actor, project, action, result)

    async def notes(self, project_id: str) -> list[dict[str, str]]:
        async with self.scope(project_id, AgentAction.LIST) as store:
            return await asyncio.to_thread(store.previews)

    async def search(
        self, project_id: str, q: str, mode: SearchMode = "local"
    ) -> list[dict[str, str]]:
        if mode == "local":
            async with self.scope(project_id, AgentAction.SEARCH) as store:
                return await asyncio.to_thread(store.previews, q)
        return await self._indexed([project_id], q, mode, scoped=False)

    async def search_projects(
        self, project_ids: list[str], q: str, mode: IndexMode = "indexed"
    ) -> list[dict[str, str]]:
        return await self._indexed(project_ids, q, mode, scoped=True)

    async def _indexed(
        self, ids: list[str], q: str, mode: IndexMode, *, scoped: bool
    ) -> list[dict[str, str]]:
        workspace, projects = await self.agents.search_scope(self.actor, ids)
        result = "failed"
        try:
            async with self.agents.projects.project_gates(
                [project.id for project in projects]
            ):
                workspace, projects = await self.agents.search_scope(self.actor, ids)
                if any(
                    [
                        project.id
                        for project in projects
                        if await self.agents.projects.rename_task_pending(project.id)
                    ]
                ):
                    raise ProjectRenameBlocked
                matches = await indexed_search(
                    self.agents.projects,
                    workspace,
                    projects,
                    q,
                    mode,
                    scoped=scoped,
                )
                result = "success"
                return matches
        finally:
            for project in projects:
                if scoped or project.visibility == "workspace_shared":
                    await self.agents.audit(
                        self.actor, project, AgentAction.SEARCH, result
                    )

    async def graph(self, project_id: str) -> dict[str, list[dict[str, object]]]:
        async with self.scope(project_id, AgentAction.GRAPH) as store:
            return await store.graph()

    async def read(self, project_id: str, path: str) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.READ) as store:
            return asdict(await markdown_files.read(store.root, path))

    async def create(self, project_id: str, path: str, content: str) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.CREATE) as store:
            result = asdict(await markdown_files.create(store.root, path, content))
            await self.agents.projects.refresh_ownership_evidence(
                self.actor.workspace_id, project_id
            )
            return result

    async def update(
        self, project_id: str, path: str, content: str, expected_sha256: str
    ) -> dict[str, str]:
        async with self.scope(project_id, AgentAction.UPDATE) as store:
            result = asdict(
                await markdown_files.update(
                    store.root, path, content, expected_sha256, history=store.history
                )
            )
            await self.agents.projects.refresh_ownership_evidence(
                self.actor.workspace_id, project_id
            )
            return result

    async def delete(self, project_id: str, path: str, expected_sha256: str) -> None:
        async with self.scope(project_id, AgentAction.DELETE) as store:
            await markdown_files.delete(store.root, path, expected_sha256)
            await self.agents.projects.refresh_ownership_evidence(
                self.actor.workspace_id, project_id
            )

    async def export(self, project_id: str, path: str) -> bytes:
        async with self.scope(project_id, AgentAction.EXPORT) as store:
            return (await markdown_files.read(store.root, path)).content.encode()

    async def attachment(self, project_id: str, path: str) -> bytes:
        async with self.scope(project_id, AgentAction.ATTACHMENT) as store:
            return await asyncio.to_thread(markdown_files.attachment, store.root, path)
