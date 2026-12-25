"""Search only projects authorized by the caller's identity policy."""

from __future__ import annotations

import asyncio
import logging

from memora.application.ports.engine import AuthorizedSearchProject
from memora.application.projects import (
    ProjectRegistryUnavailable,
)
from memora.domain.agents import IndexMode
from memora.domain.engine import (
    EngineBindingMismatchError,
    EngineError,
)
from memora.infrastructure.db.models import Project, Workspace
from memora.infrastructure.notes import local_views
from memora.infrastructure.runtime.layout import shared_engine

logger = logging.getLogger(__name__)


class SemanticUnavailable(Exception):
    pass


class IndexUnavailable(Exception):
    pass


def _shared_mode() -> bool:
    try:
        return shared_engine()
    except RuntimeError:
        return False


def _engine_for(registry: object):
    engine = getattr(registry, "engine", None)
    if engine is not None:
        return engine
    from memora.infrastructure.engines.factory import default_engine

    return default_engine()


async def indexed_search(
    registry,
    workspace: Workspace,
    projects: list[Project],
    q: str,
    mode: IndexMode,
    *,
    scoped: bool,
) -> list[dict[str, str]]:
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
    targets = [
        AuthorizedSearchProject(
            project_id=str(project.id),
            external_id=str(project.memory_project_id),
            root_path=root,
        )
        for project, root in zip(projects, roots, strict=True)
    ]
    engine = _engine_for(registry)
    scope = engine.scope_for_workspace(workspace)
    multi_project = scoped or len(targets) > 1 or _shared_mode()
    try:
        hits = await engine.search.search(
            scope, targets, q, mode, multi_project=multi_project
        )
    except EngineBindingMismatchError as error:
        logger.warning(
            "工作区 %s 项目 %s 索引检索被拒绝（binding_mismatch）",
            workspace_id,
            ",".join(str(p.id) for p in projects),
        )
        raise ProjectRegistryUnavailable from error
    except (EngineError, OSError) as error:
        if mode != "indexed":
            raise SemanticUnavailable from error
        raise IndexUnavailable from error
    by_project = {target.project_id: target for target in targets}
    matches: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for hit in hits:
        identity = (hit.project_id, hit.file_path)
        if identity in seen:
            continue
        seen.add(identity)
        target = by_project.get(hit.project_id)
        if target is None:
            logger.warning(
                "工作区 %s 项目 %s 索引检索被拒绝（binding_mismatch）",
                workspace_id,
                hit.project_id,
            )
            raise ProjectRegistryUnavailable
        previews = await asyncio.to_thread(
            local_views.note_previews, target.root_path, "", [hit.file_path]
        )
        for preview in previews:
            row = dict(preview)
            if scoped:
                row["project_id"] = hit.project_id
            matches.append(row)
    return matches
