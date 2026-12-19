"""Administrator-only runtime management and platform overview routes."""

import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select

from basic_memory_platform.api.dependencies import project_root
from basic_memory_platform.api.workspace import RebuildRequest
from basic_memory_platform.application.indexing import IndexBusy, IndexJob
from basic_memory_platform.application.installations import (
    Installation,
    InstallationBusy,
    InstallationService,
)
from basic_memory_platform.auth import administrator, authenticated_user
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace
from basic_memory_platform.infrastructure.db.session import DATA_ROOT, sessions
from basic_memory_platform.infrastructure.runtime.layout import (
    SharedEngine,
    engine_home,
    shared_engine,
)
from basic_memory_platform.infrastructure.runtime.packages import installation_status
from basic_memory_platform.manager import runtime_active
from basic_memory_platform.workspace import workspace_summary

router = APIRouter(prefix="/api", tags=["platform administration"])


@router.get("/installation")
async def installation(_: User = Depends(authenticated_user)) -> dict[str, object]:
    return await installation_status(DATA_ROOT)


def _service(request: Request) -> InstallationService:
    return request.app.state.installations


@router.get("/installation/job")
async def job_status(
    response: Response,
    service: InstallationService = Depends(_service),
    _: User = Depends(authenticated_user),
) -> Installation | None:
    response.headers["Cache-Control"] = "no-store"
    return service.current


@router.get("/installation/local")
async def local_version(_: User = Depends(authenticated_user)) -> dict[str, object]:
    return await installation_status(DATA_ROOT, local_only=True)


@router.get("/admin/overview")
async def platform_overview(
    response: Response,
    _: User = Depends(administrator),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    async with sessions() as session:
        user_count = await session.scalar(select(func.count()).select_from(User))
        workspaces = (await session.scalars(select(Workspace))).all()
        projects = (
            await session.scalars(select(Project).where(Project.state == "active"))
        ).all()

    workspaces_by_id = {workspace.id: workspace for workspace in workspaces}
    scoped_projects: list[tuple[Workspace, Project, Path]] = []
    for project in projects:
        workspace = workspaces_by_id.get(project.workspace_id)
        if workspace is None:
            continue
        root = await project_root(workspace, project)
        scoped_projects.append((workspace, project, root))
    limit = asyncio.Semaphore(4)

    async def counts(
        workspace: Workspace, project: Project, root: Path
    ) -> dict[str, object]:
        async with limit:
            return await workspace_summary(
                engine_home(DATA_ROOT, Path(workspace.data_dir)),
                root,
                project.memory_project_id,
                include_previews=False,
            )

    summaries = await asyncio.gather(*(counts(*item) for item in scoped_projects))
    installation = await installation_status(DATA_ROOT, local_only=True)

    vector_counts = {"total": 0, "ready": 0, "pending": 0}
    for summary in summaries:
        vectors = summary.get("vectors")
        if isinstance(vectors, dict):
            for key in vector_counts:
                vector_counts[key] += int(vectors.get(key, 0))

    return {
        "users": user_count,
        "workspaces": len(workspaces),
        "projects": len(projects),
        "notes": sum(int(summary.get("notes", 0)) for summary in summaries),
        "storage_bytes": sum(
            int(summary.get("storage_bytes", 0)) for summary in summaries
        ),
        "vectors": vector_counts,
        "basic_memory": installation,
    }


@router.post("/installation/{action}", status_code=202)
async def start_installation(
    action: Literal["install", "upgrade"],
    _: User = Depends(administrator),
    service: InstallationService = Depends(_service),
    version: str | None = Query(
        None, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32
    ),
) -> Installation:
    try:
        return await service.start(action, version)
    except InstallationBusy as error:
        raise HTTPException(409, "Installation already in progress") from error
    except OSError as error:
        raise HTTPException(503, "Cannot save installation state") from error


def _shared_scope(_: User = Depends(administrator)) -> SharedEngine:
    if not shared_engine():
        raise HTTPException(404, "Shared engine disabled")
    return SharedEngine(str(DATA_ROOT / "shared-engine"))


@router.get("/admin/engine/vector-job")
async def shared_status(
    request: Request, response: Response, scope: SharedEngine = Depends(_shared_scope)
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "job": await request.app.state.indexing.current(scope),
        "running": runtime_active(Path(scope.data_dir)),
    }


@router.post("/admin/engine/vector-job", status_code=202)
async def shared_rebuild(
    request: Request, data: RebuildRequest, scope: SharedEngine = Depends(_shared_scope)
) -> IndexJob:
    try:
        return await request.app.state.indexing.submit(scope, data.full)
    except IndexBusy as error:
        raise HTTPException(409, "共享引擎正在维护") from error
    except OSError as error:
        raise HTTPException(503, "无法保存索引任务") from error


@router.post("/admin/engine/restart", status_code=202)
async def shared_restart(
    request: Request, scope: SharedEngine = Depends(_shared_scope)
) -> IndexJob:
    try:
        return await request.app.state.indexing.restart(scope)
    except IndexBusy as error:
        raise HTTPException(409, "共享引擎正在维护") from error
    except OSError as error:
        raise HTTPException(503, "无法保存维护任务") from error
