"""Owner-only read model for the knowledge homepage."""

import asyncio
from dataclasses import dataclass

from basic_memory_platform.application.agents import AgentService
from basic_memory_platform.application.projects import ProjectService
from basic_memory_platform.infrastructure.db.models import Workspace
from basic_memory_platform.infrastructure.notes.views import project_activity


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
    recent: list[RecentNote] = []
    for project in active:
        root = await projects.project_root(workspace, project)
        count, edges, updates = await asyncio.to_thread(project_activity, root)
        notes += count
        links += edges
        recent.extend(RecentNote(project.id, path, stamp) for stamp, path in updates)
        recent.sort(key=lambda item: item.modified, reverse=True)
        del recent[6:]
    return KnowledgeOverview(
        len(active), notes, links, await agents.credential_count(workspace), recent
    )
