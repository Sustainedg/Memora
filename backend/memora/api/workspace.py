"""HTTP routes for Project-scoped dashboards, graphs, and Basic Memory APIs."""

import asyncio
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from memora.api.dependencies import (
    MISSING_DIRECTORY_HINT,
    Action,
    agents,
    project_access,
    project_payload,
    projects,
)
from memora.application.indexing import IndexBusy, IndexJob
from memora.application.overview import (
    KnowledgeOverview,
    knowledge_overview,
)
from memora.application.projects import (
    ProjectNotFound,
    ProjectPathViolation,
    ProjectQuarantined,
    ProjectStorageMissing,
)
from memora.auth import authenticated_user, user_workspace
from memora.infrastructure.db.models import Project, User, Workspace
from memora.infrastructure.db.session import DATA_ROOT
from memora.infrastructure.notes.views import (
    resolve_project_bindings,
    workspace_graph,
    workspace_summary,
)
from memora.infrastructure.project_storage import (
    StoragePathViolation,
    UserStorage,
    project_directory_state,
)
from memora.infrastructure.runtime.layout import shared_engine
from memora.manager import (
    ensure_api_server,
    restart_workspace,
    runtime_active,
    switch_maintenance_active,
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
    # Read the index snapshot before taking the project gate: the snapshot
    # needs the workspace's index lock, which save_settings holds while it
    # waits for the workspace lock. Taking the gate first would make the
    # gate -> index-lock order race the rename's workspace -> gate order.
    workspace = await user_workspace(user)
    job = (
        None if shared_engine() else await request.app.state.indexing.current(workspace)
    )
    async with project_access(user, project_id, Action.SUMMARY) as access:
        workspace, project = access.workspace, access.project
        storage = projects.storage(workspace)
        external = await projects.resolve_memory_id(workspace, project)
        if project.memory_project_id and project.memory_project_id != external:
            external = None
        stats = await workspace_summary(
            storage, access.root, external, include_previews=False, vectors_only=True
        )
        return {
            "job": job,
            "vectors": stats["vectors"],
            "running": runtime_active(storage.engine_start_dir),
            "sync_pending": workspace.sync_pending or not external,
        }


@router.get("/workspace/storage")
async def workspace_storage_view(
    response: Response, user: User = Depends(authenticated_user)
) -> dict[str, object]:
    """Human-only read-only view of one workspace's own relative storage layout.

    Every path is relative to MEMORA_DATA_DIR and derived from storage objects;
    the response never contains absolute paths and never starts an engine.
    """
    response.headers["Cache-Control"] = "no-store"
    workspace = await user_workspace(user)
    storage = projects.user_storage(workspace)
    try:
        sync_root = storage.project_root_dir.relative_to(storage.data_root).as_posix()
    except ValueError as error:  # pragma: no cover - storage invariant
        raise HTTPException(503, "存储布局暂不可用，请重试") from error
    projects_list: list[dict[str, object]] = []
    all_rows = [(item, False) for item in await projects.list_active(workspace)] + [
        (item, True) for item in await projects.list_archived(workspace)
    ]
    async with projects.project_gates([item.id for item, _ in all_rows]):
        tasks = await projects.recoverable_tasks_for_workspace(workspace)
        prepared: list[tuple[dict[str, object], Project, Path | None, bool]] = []
        ready_roots: set[Path] = set()
        for item, archived in all_rows:
            status = "ready"
            hint = ""
            root: Path | None = None
            if not archived:
                try:
                    item = await projects.get_active(workspace, item.id)
                except ProjectNotFound:
                    continue
            # Classify with the exact on-disk directory name first so Windows
            # case-only external renames are reported as missing instead of
            # resolving through the case-insensitive filesystem.
            directory_state = (
                await asyncio.to_thread(
                    project_directory_state, storage, item.directory_name
                )
                if item.directory_name
                else "missing"
            )
            if directory_state == "missing":
                status = "missing"
                hint = MISSING_DIRECTORY_HINT
            elif directory_state == "invalid":
                status = "conflict"
                hint = "目录状态异常，无法安全访问"
            else:
                try:
                    root = await projects.project_root(workspace, item)
                except ProjectQuarantined:
                    status = "conflict"
                    hint = "项目目录已被替换并隔离，请通过重新关联恢复原始目录"
                except ProjectStorageMissing:
                    status = "missing"
                    hint = MISSING_DIRECTORY_HINT
                except ProjectPathViolation:
                    status = "conflict"
                    hint = "目录状态异常，无法安全访问"
            relative = ""
            if status == "ready" and root is not None:
                relative = root.relative_to(storage.data_root).as_posix()
                if not archived:
                    ready_roots.add(root)
            else:
                relative = _relative_directory(storage, item)
            task = tasks.get(item.id)
            entry: dict[str, object] = {
                "id": item.id,
                "name": item.name,
                "path": relative,
                "directory_status": status,
                "registration": "archived" if archived else "unregistered",
                "is_default": bool(item.is_default and not archived),
                "archived": archived,
                "hint": hint,
                "task": (
                    {
                        "operation": task.operation,
                        "stage": task.stage,
                        "retryable": task.stage
                        in {"prepared", "directory_moved", "committed"},
                    }
                    if task is not None
                    else None
                ),
            }
            prepared.append(
                (entry, item, root if status == "ready" else None, archived)
            )
        # Read the engine registry at most once per request instead of once per
        # ready project, so a PostgreSQL-backed engine never opens a connection
        # for every row in the storage view.
        bindings = (
            await resolve_project_bindings(projects.storage(workspace), ready_roots)
            if ready_roots
            else {}
        )
        for entry, item, root, archived in prepared:
            if not archived and root is not None:
                binding = bindings.get(root)
                external = binding[0] if binding else None
                entry["registration"] = (
                    "registered"
                    if external and item.memory_project_id == external
                    else "unregistered"
                )
            projects_list.append(entry)
    return {
        "users": f"users/{storage.owner_id}",
        "user_id": storage.owner_id,
        "sync_root": sync_root,
        "shared_engine": shared_engine(),
        "sync_pending": bool(workspace.sync_pending),
        "projects": projects_list,
    }


def _relative_directory(storage: UserStorage, item: Project) -> str:
    """Best-effort relative directory for entries whose root cannot be validated."""
    if not item.directory_name:
        return ""
    try:
        return (
            storage.project_root(item.directory_name)
            .relative_to(storage.data_root)
            .as_posix()
        )
    except (ValueError, StoragePathViolation):
        return ""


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
    async with project_access(user, project_id, Action.SUMMARY) as access:
        workspace, project = access.workspace, access.project
        storage = projects.storage(workspace)
        runtime = await ensure_api_server(storage, DATA_ROOT)
        root = access.root
        memory_project_id = (
            await projects.resolve_memory_id(workspace, project)
            if runtime.get("running")
            else None
        )
        if project.memory_project_id and project.memory_project_id != memory_project_id:
            memory_project_id = None
        summary = await workspace_summary(storage, root, memory_project_id)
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
    async with project_access(user, project_id, Action.GRAPH) as access:
        return await workspace_graph(access.root)


async def _proxy_project_memory(
    workspace: Workspace, project: Project, path: str, request: Request
) -> Response:
    _require_private_engine()
    if switch_maintenance_active() and request.method.upper() not in {
        "GET",
        "HEAD",
        "QUERY",
    }:
        raise HTTPException(409, "引擎切换维护中，暂不接受写入，请稍后重试")
    if (
        path.startswith(("/", "\\"))
        or "\\" in path
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        raise HTTPException(404, "Basic Memory route not found")
    storage = projects.storage(workspace)
    runtime = await ensure_api_server(storage, DATA_ROOT)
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
    async with project_access(user, project_id, Action.PROXY) as access:
        return await _proxy_project_memory(
            access.workspace, access.project, path, request
        )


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
    async with project_access(user, project_id, Action.PROXY) as access:
        return await _proxy_project_memory(
            access.workspace, access.project, path, request
        )


@router.post("/workspace/runtime/restart")
async def restart(user: User = Depends(authenticated_user)) -> dict[str, bool]:
    workspace = await user_workspace(user)
    _require_private_engine()
    return {"running": await restart_workspace(projects.storage(workspace), DATA_ROOT)}
