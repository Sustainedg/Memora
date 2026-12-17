"""HTTP routes for Project-scoped dashboards, graphs, and Basic Memory APIs."""

from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from basic_memory_platform.api.dependencies import (
    active_project,
    project_payload,
    project_root,
    projects,
)
from basic_memory_platform.auth import authenticated_user, user_workspace
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace
from basic_memory_platform.infrastructure.db.session import DATA_ROOT
from basic_memory_platform.manager import ensure_api_server
from basic_memory_platform.workspace import (
    resolve_basic_memory_project_id,
    workspace_graph,
    workspace_summary,
)

router = APIRouter(prefix="/api", tags=["workspace"])


@router.get("/dashboard")
async def dashboard_status(
    project_id: str | None = Query(default=None),
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    workspace = await user_workspace(user)
    project = await active_project(workspace, project_id)
    home = Path(workspace.data_dir)
    runtime = await ensure_api_server(home, DATA_ROOT)
    memory_project_id = project.memory_project_id
    root = await project_root(workspace, project)
    if runtime.get("running") and not memory_project_id:
        memory_project_id = await resolve_basic_memory_project_id(home, root)
        if memory_project_id:
            await projects.persist_memory_id(workspace, project, memory_project_id)
    summary = await workspace_summary(home, root, memory_project_id)
    return {
        **summary,
        "project": project_payload(project),
        "runtime": runtime,
        "api_base": f"/api/workspace/projects/{project.id}/memory",
    }


@router.get("/workspace/graph")
async def graph_data(
    project_id: str | None = Query(default=None),
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    workspace = await user_workspace(user)
    project = await active_project(workspace, project_id)
    root = await project_root(workspace, project)
    return await workspace_graph(Path(workspace.data_dir), root)


@router.get("/workspace/projects/{project_id}/graph")
async def project_graph_data(
    project_id: str, user: User = Depends(authenticated_user)
) -> dict[str, object]:
    workspace = await user_workspace(user)
    project = await active_project(workspace, project_id)
    root = await project_root(workspace, project)
    return await workspace_graph(Path(workspace.data_dir), root)


async def _proxy_project_memory(
    workspace: Workspace, project: Project, path: str, request: Request
) -> Response:
    if (
        path.startswith(("/", "\\"))
        or "\\" in path
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        raise HTTPException(404, "Basic Memory route not found")
    home = Path(workspace.data_dir)
    runtime = await ensure_api_server(home, DATA_ROOT)
    if not runtime.get("running"):
        raise HTTPException(
            503, str(runtime.get("reason", "Basic Memory is unavailable"))
        )

    memory_project_id = project.memory_project_id
    if not memory_project_id:
        root = await project_root(workspace, project)
        memory_project_id = await resolve_basic_memory_project_id(home, root)
    if not memory_project_id:
        raise HTTPException(409, "Basic Memory project is still initializing")
    if not project.memory_project_id:
        await projects.persist_memory_id(workspace, project, memory_project_id)

    runtime_url = runtime.get("url")
    if not isinstance(runtime_url, str):
        raise HTTPException(503, "Basic Memory API has no active endpoint")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            upstream = await client.request(
                request.method,
                f"{runtime_url}/v2/projects/{memory_project_id}/{path}",
                params=request.query_params,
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
    workspace = await user_workspace(user)
    project = await active_project(workspace, project_id)
    return await _proxy_project_memory(workspace, project, path, request)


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
    workspace = await user_workspace(user)
    project = await active_project(workspace, project_id)
    return await _proxy_project_memory(workspace, project, path, request)
