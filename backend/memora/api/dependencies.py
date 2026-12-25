"""Shared application services injected by HTTP routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC
from enum import StrEnum
from pathlib import Path

from fastapi import HTTPException

from memora.application.agents import AgentService
from memora.application.projects import (
    ProjectNotFound,
    ProjectPathViolation,
    ProjectQuarantined,
    ProjectRegistryUnavailable,
    ProjectService,
    ProjectStorageMissing,
)
from memora.auth import user_workspace
from memora.domain.engine import EngineDeploymentMode, EngineScope
from memora.infrastructure.db.models import Project, User, Workspace
from memora.infrastructure.db.session import DATA_ROOT, sessions
from memora.infrastructure.engines.factory import bind_runtime, default_engine

logger = logging.getLogger(__name__)


projects = ProjectService(sessions, DATA_ROOT, engine=default_engine(DATA_ROOT))
agents = AgentService(sessions, projects)


async def publish_before_start(storage: object) -> bool:
    """Republish the authorized project map for the storage about to start.

    The result decides whether an engine process may start at all, so a failed
    publication refuses the start instead of scanning a stale configuration.
    """
    from memora.infrastructure.project_storage import (
        SharedEngineStorage,
        UserStorage,
    )

    include = projects.publication_include()
    if isinstance(storage, SharedEngineStorage):
        # Do not rewrite the shared project map or spawn the engine while an
        # uncoordinated start would race an unresolved bound relocation task.
        if not include and await projects.has_pending_relocation_bindings(storage):
            logger.warning("共享引擎存在待恢复的已绑定迁移任务，暂缓普通启动")
            return False
        # The shared engine serves every owner.
        published = await projects._publish_all(
            await projects.maintenance_workspaces(),
            shared=True,
            include_project_ids=include,
        )
        # A published map that still registers a now-missing directory must not
        # start the engine: Basic Memory would recreate that directory and
        # clobber a project awaiting offline reassociation.
        return published and await projects.engine_start_safe(storage, shared=True)
    if not isinstance(storage, UserStorage):
        return True
    for workspace in await projects.maintenance_workspaces():
        if projects.user_storage(workspace) == storage:
            if not include and await projects.has_pending_relocation_bindings(storage):
                logger.warning(
                    "工作区 %s 存在待恢复的已绑定迁移任务，暂缓普通启动",
                    workspace.id,
                )
                return False
            published = await projects._publish_all(
                [workspace],
                shared=False,
                include_project_ids=include,
            )
            return published and await projects.engine_start_safe(storage, workspace)
    return True


async def publish_scope_before_start(scope: EngineScope) -> bool:
    from memora.infrastructure.project_storage import (
        SharedEngineStorage,
        UserStorage,
    )

    if scope.mode == EngineDeploymentMode.SHARED:
        storage: object = SharedEngineStorage.for_root(DATA_ROOT)
    else:
        storage = UserStorage.for_workspace(
            DATA_ROOT, scope.owner_id or "", scope.workspace_data_dir or ""
        )
    return await publish_before_start(storage)


_default_engine = default_engine(DATA_ROOT)
bind_runtime(_default_engine.runtime)
_default_engine.runtime.set_pre_start_hook(publish_scope_before_start)


MISSING_DIRECTORY_HINT = (
    "目录缺失：请暂停同步，检查挂载并恢复原目录及其中的原始文件"
    "（相对路径见存储面板）；不要新建同名空文件夹，也不要删除登记来重建项目"
)


class Action(StrEnum):
    READ = "read"
    WRITE = "write"
    HISTORY = "history"
    GRAPH = "graph"
    SUMMARY = "summary"
    PROXY = "proxy"


@dataclass(frozen=True)
class ProjectAccess:
    workspace: Workspace
    project: Project
    root: Path


@asynccontextmanager
async def project_access(
    user: User, project_id: str | None, action: Action
) -> AsyncIterator[ProjectAccess]:
    """Drain project-scoped file access across a relocation task."""
    if (
        action is Action.WRITE
        and projects.engine.runtime.is_switch_maintenance_active()
    ):
        raise HTTPException(409, "引擎切换维护中，暂不接受写入，请稍后重试")
    workspace = await user_workspace(user)
    if workspace.owner_id != user.id or not isinstance(action, Action):
        raise HTTPException(404, "Project not found")
    selected = await active_project(workspace, project_id)
    async with projects.project_gate(selected.id):
        project = await active_project(workspace, selected.id)
        if await projects.rename_task_pending(project.id):
            raise HTTPException(409, "项目迁移任务需要处理后再重试")
        root = await project_root(workspace, project)
        yield ProjectAccess(workspace, project, root)


async def active_project(workspace: Workspace, project_id: str | None) -> Project:
    """Resolve an active, workspace-owned Project or return a typed HTTP error."""
    try:
        return await projects.get_active(workspace, project_id)
    except ProjectNotFound as error:
        raise HTTPException(404, "Project not found") from error
    except ProjectPathViolation as error:
        raise HTTPException(
            500, "Project storage is outside its owning workspace"
        ) from error
    except ProjectRegistryUnavailable as error:
        raise HTTPException(
            503, "Could not synchronize the Basic Memory project registry"
        ) from error


async def project_root(workspace: Workspace, project: Project) -> Path:
    """Return the service-validated filesystem root for the authorized Project."""
    try:
        return await projects.project_root(workspace, project)
    except ProjectQuarantined as error:
        raise HTTPException(
            409, "Project directory was replaced and is quarantined"
        ) from error
    except ProjectStorageMissing as error:
        raise HTTPException(409, "Original project directory is missing") from error
    except ProjectPathViolation as error:
        raise HTTPException(
            500, "Project storage is outside its owning workspace"
        ) from error


def project_payload(project: Project) -> dict[str, object]:
    """Serialize Project metadata without exposing paths or upstream identifiers."""
    created_at = project.created_at
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return {
        "id": project.id,
        "name": project.name,
        "is_default": project.is_default,
        "visibility": project.visibility,
        "state": project.state,
        "created_at": created_at.isoformat() if created_at else None,
        "revision": project.revision,
    }
