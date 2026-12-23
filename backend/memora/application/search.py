"""Search only projects authorized by the caller's identity policy."""

import logging

import httpx

from memora.application.projects import (
    ProjectRegistryUnavailable,
    ProjectService,
)
from memora.domain.agents import IndexMode
from memora.infrastructure.db.models import Project, Workspace
from memora.infrastructure.notes.adapter import (
    BasicMemoryAdapter,
    SearchTarget,
    scoped_search,
)
from memora.infrastructure.notes.views import resolve_project_bindings
from memora.infrastructure.runtime.layout import shared_engine

logger = logging.getLogger(__name__)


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
    storage = registry.storage(workspace)
    history = registry.user_storage(workspace)
    workspace_id = getattr(workspace, "id", "unknown")
    roots = [await registry.project_root(workspace, p) for p in projects]
    if any(not p.memory_project_id for p in projects):
        missing = [p.id for p in projects if not p.memory_project_id]
        logger.warning(
            "工作区 %s 索引检索被拒绝（missing_memory_id）：%s",
            workspace_id,
            ",".join(missing),
        )
        raise ProjectRegistryUnavailable
    bindings = await resolve_project_bindings(storage, set(roots))
    targets: dict[int, SearchTarget] = {}
    for project, root in zip(projects, roots, strict=True):
        binding = bindings.get(root)
        if not binding or binding[0] != project.memory_project_id:
            logger.warning(
                "工作区 %s 项目 %s 索引检索被拒绝（%s）",
                workspace_id,
                project.id,
                "binding_missing" if not binding else "binding_mismatch",
            )
            raise ProjectRegistryUnavailable
        if binding[1] in targets:
            logger.warning(
                "工作区 %s 项目 %s 索引检索被拒绝（binding_duplicate_internal_id）",
                workspace_id,
                project.id,
            )
            raise ProjectRegistryUnavailable
        targets[binding[1]] = SearchTarget(
            project.id,
            binding[0],
            BasicMemoryAdapter(root, history.history_dir(project.id)),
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
    except ValueError as error:
        # The engine answered with results that do not match the authorized
        # project numbering, so the whole request is refused as a mapping
        # problem instead of returning a partial result.
        logger.warning(
            "工作区 %s 索引检索被拒绝（search_result_identity_mismatch）：%s",
            workspace_id,
            ",".join(p.id for p in projects),
        )
        raise ProjectRegistryUnavailable from error
    except (
        ProjectRegistryUnavailable,
        httpx.HTTPError,
        OSError,
    ) as error:
        if mode != "indexed":
            raise SemanticUnavailable from error
        raise IndexUnavailable from error
    return matches
