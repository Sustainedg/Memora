"""Search only projects authorized by the caller's identity policy."""

from pathlib import Path

import httpx

from basic_memory_platform.application.projects import (
    ProjectRegistryUnavailable,
    ProjectService,
)
from basic_memory_platform.domain.agents import IndexMode
from basic_memory_platform.infrastructure.db.models import Project, Workspace
from basic_memory_platform.infrastructure.notes.adapter import (
    BasicMemoryAdapter,
    SearchTarget,
    scoped_search,
)
from basic_memory_platform.infrastructure.notes.views import resolve_project_bindings
from basic_memory_platform.infrastructure.runtime.layout import shared_engine


class SemanticUnavailable(Exception):
    pass


class IndexUnavailable(Exception):
    pass


async def indexed_search(
    registry: ProjectService,
    workspace: Workspace,
    projects: list[Project],
    q: str,
    mode: IndexMode,
    *,
    scoped: bool,
) -> list[dict[str, str]]:
    home = Path(workspace.data_dir)
    roots = [await registry.project_root(workspace, p) for p in projects]
    if any(not p.memory_project_id for p in projects):
        raise ProjectRegistryUnavailable
    bindings = await resolve_project_bindings(registry.home(workspace), set(roots))
    targets: dict[int, SearchTarget] = {}
    for project, root in zip(projects, roots, strict=True):
        binding = bindings.get(root)
        if (
            not binding
            or binding[0] != project.memory_project_id
            or binding[1] in targets
        ):
            raise ProjectRegistryUnavailable
        targets[binding[1]] = SearchTarget(
            project.id,
            binding[0],
            BasicMemoryAdapter(root, home / "history" / project.id),
        )
    try:
        url = await registry.runtime_url(workspace)
        if scoped or shared_engine():
            matches = await scoped_search(url, targets, q, mode)
            if not scoped:
                for match in matches:
                    match.pop("project_id")
        else:
            target = next(iter(targets.values()))
            matches = await target.store.indexed(url, target.external_id, q, mode)
    except (
        ProjectRegistryUnavailable,
        httpx.HTTPError,
        ValueError,
        OSError,
    ) as error:
        if mode != "indexed":
            raise SemanticUnavailable from error
        raise IndexUnavailable from error
    return matches
