"""Owner-only read model for the knowledge homepage."""

import asyncio
from dataclasses import dataclass

from memora.application.agents import AgentService
from memora.application.projects import ProjectNotFound, ProjectService
from memora.infrastructure.db.models import Workspace
from memora.infrastructure.notes.local_views import project_activity


@dataclass(frozen=True)
class RecentNote:
    project_id: str
    path: str
    modified: int


@dataclass(frozen=True)
class KnowledgeOverview:
    projects: int
    notes: int
    links: int
    credentials: int
    recent: list[RecentNote]


async def knowledge_overview(
    workspace: Workspace, projects: ProjectService, agents: AgentService
) -> KnowledgeOverview:
    # Same owner scope as project discovery. Never use an upstream default.
    active = await projects.list_active(workspace)
    notes = links = 0
    included = 0
    recent: list[RecentNote] = []
    for project in active:
        async with projects.project_gate(project.id):
            try:
                project = await projects.get_active(workspace, project.id)
            except ProjectNotFound:
                continue
            if await projects.rename_task_pending(project.id):
                continue
            root = await projects.project_root(workspace, project)
            count, edges, updates = await asyncio.to_thread(project_activity, root)
        included += 1
        notes += count
        links += edges
        recent.extend(RecentNote(project.id, path, stamp) for stamp, path in updates)
        recent.sort(key=lambda item: item.modified, reverse=True)
        del recent[6:]
    return KnowledgeOverview(
        included, notes, links, await agents.credential_count(workspace), recent
    )
