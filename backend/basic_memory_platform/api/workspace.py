"""HTTP routes for Project-scoped dashboards, graphs, and Basic Memory APIs."""

from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from basic_memory_platform.api.dependencies import (
    Action,
    agents,
    owner_access,
    project_payload,
    projects,
)
from basic_memory_platform.application.indexing import IndexBusy, IndexJob
from basic_memory_platform.application.overview import (
    KnowledgeOverview,
    knowledge_overview,
)
from basic_memory_platform.application.projects import ProjectPathViolation
from basic_memory_platform.auth import authenticated_user, user_workspace
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace
from basic_memory_platform.infrastructure.db.session import DATA_ROOT
from basic_memory_platform.infrastructure.runtime.layout import shared_engine
from basic_memory_platform.manager import (
    ensure_api_server,
    restart_workspace,
    runtime_active,
)
from basic_memory_platform.workspace import (
    workspace_graph,
    workspace_summary,
)

router = APIRouter(prefix="/api", tags=["workspace"])


def _require_private_engine() -> None:
    if shared_engine():
        raise HTTPException(403, "Private engine required")


class RebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    full: bool


@router.post("/workspace/vector-job", status_code=202)
async def rebuild_vectors(
    request: Request, data: RebuildRequest, user: User = Depends(authenticated_user)
) -> IndexJob:
    _require_private_engine()
    workspace = await user_workspace(user)
    try:
        return await request.app.state.indexing.submit(workspace, data.full)
    except OSError as error:
        raise HTTPException(503, "无法保存索引任务，请检查存储空间和权限") from error
    except IndexBusy as error:
        raise HTTPException(409, "当前工作区已有索引任务") from error


@router.get("/workspace/vector-job")
async def vector_status(
    request: Request,
    response: Response,
    project_id: str = Query(min_length=1, max_length=36),
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    access = await owner_access(user, project_id, Action.SUMMARY)
    workspace, project = access.workspace, access.project
    home = projects.home(workspace)
    job = (
        None if shared_engine() else await request.app.state.indexing.current(workspace)
    )
    external = await projects.resolve_memory_id(workspace, project)
    if project.memory_project_id and project.memory_project_id != external:
        external = None
    stats = await workspace_summary(
        home, access.root, external, include_previews=False, vectors_only=True
    )
    return {
        "job": job,
        "vectors": stats["vectors"],
        "running": runtime_active(home),
        "sync_pending": workspace.sync_pending or not external,
    }


@router.get("/workspace/overview")
async def personal_overview(
    response: Response, user: User = Depends(authenticated_user)
) -> KnowledgeOverview:
    response.headers["Cache-Control"] = "no-store"
    workspace = await user_workspace(user)
    try:
        return await knowledge_overview(workspace, projects, agents)
    except (ProjectPathViolation, OSError) as exc:
        raise HTTPException(503, "知识概览暂不可用，请重试") from exc


@router.get("/dashboard")
async def dashboard_status(
    project_id: str | None = Query(default=None),
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    access = await owner_access(user, project_id, Action.SUMMARY)
    workspace, project = access.workspace, access.project
    home = projects.home(workspace)
    runtime = await ensure_api_server(home, DATA_ROOT)
    root = access.root
    memory_project_id = (
        await projects.resolve_memory_id(workspace, project)
        if runtime.get("running")
        else None
    )
    if project.memory_project_id and project.memory_project_id != memory_project_id:
        memory_project_id = None
    summary = await workspace_summary(home, root, memory_project_id)
    return {
        **summary,
        "project": project_payload(project),
        "runtime": {k: v for k, v in runtime.items() if k != "url"},
        "sync_pending": workspace.sync_pending or not memory_project_id,
        "api_base": ""
        if shared_engine()
        else f"/api/workspace/projects/{project.id}/memory",
    }


@router.get("/workspace/graph")
@router.get("/workspace/projects/{project_id}/graph")
async def graph_data(
    project_id: str | None = None, user: User = Depends(authenticated_user)
) -> dict[str, object]:
    access = await owner_access(user, project_id, Action.GRAPH)
    return await workspace_graph(Path(access.workspace.data_dir), access.root)


async def _proxy_project_memory(
    workspace: Workspace, project: Project, path: str, request: Request
) -> Response:
    _require_private_engine()
    if (
        path.startswith(("/", "\\"))
        or "\\" in path
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        raise HTTPException(404, "Basic Memory route not found")
    home = projects.home(workspace)
    runtime = await ensure_api_server(home, DATA_ROOT)
    if not runtime.get("running"):
        raise HTTPException(
            503, str(runtime.get("reason", "Basic Memory is unavailable"))
        )

    memory_project_id = await projects.resolve_memory_id(workspace, project)
    if not memory_project_id or (
        project.memory_project_id and project.memory_project_id != memory_project_id
    ):
        raise HTTPException(409, "Project mapping needs synchronization")
    runtime_url = runtime.get("url")
    if not isinstance(runtime_url, str):
        raise HTTPException(503, "Basic Memory API has no active endpoint")
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            upstream = await client.request(
                request.method,
                f"{runtime_url}/v2/projects/{memory_project_id}/{path}",
                params=[
                    (k, v)
                    for k, v in request.query_params.multi_items()
                    if k != "project_id"
                ],
                content=await request.body(),
                headers={
                    key: value
                    for key, value in request.headers.items()
                    if key.lower() not in {"host", "authorization", "content-length"}
                },
            )
    except httpx.HTTPError as error:
        raise HTTPException(
            502, "Could not reach the workspace Basic Memory API"
        ) from error
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
        headers={
            key: value
            for key, value in upstream.headers.items()
            if key.lower() in {"accept-query"}
        },
    )


@router.api_route(
    "/workspace/projects/{project_id}/memory/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "QUERY"],
)
async def project_memory_api_proxy(
    project_id: str,
    path: str,
    request: Request,
    user: User = Depends(authenticated_user),
) -> Response:
    access = await owner_access(user, project_id, Action.PROXY)
    return await _proxy_project_memory(access.workspace, access.project, path, request)


@router.api_route(
    "/memory/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "QUERY"],
    deprecated=True,
)
async def memory_api_proxy(
    path: str,
    request: Request,
    project_id: str = Query(..., description="Platform Project ID"),
    user: User = Depends(authenticated_user),
) -> Response:
    access = await owner_access(user, project_id, Action.PROXY)
    return await _proxy_project_memory(access.workspace, access.project, path, request)


@router.post("/workspace/runtime/restart")
async def restart(user: User = Depends(authenticated_user)) -> dict[str, bool]:
    workspace = await user_workspace(user)
    _require_private_engine()
    return {"running": await restart_workspace(Path(workspace.data_dir), DATA_ROOT)}
