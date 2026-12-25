"""HTTP routes for Project-scoped dashboards, graphs, and Basic Memory APIs."""

import asyncio
from pathlib import Path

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
from memora.domain.engine import EngineUnavailableError
from memora.infrastructure.db.models import Project, User, Workspace
from memora.infrastructure.notes.local_views import (
    local_summary_async,
    workspace_graph,
)
from memora.infrastructure.project_storage import (
    StoragePathViolation,
    UserStorage,
    project_directory_state,
)
from memora.infrastructure.runtime.layout import shared_engine

router = APIRouter(prefix="/api", tags=["workspace"])


def switch_maintenance_active() -> bool:
    return projects.engine.runtime.is_switch_maintenance_active()


def _require_private_engine() -> None:
    if shared_engine():
        raise HTTPException(403, "Private engine required")


async def _project_summary(
    engine: object,
    scope: object,
    root: Path | None,
    memory_project_id: str | None,
    *,
    include_previews: bool = True,
    vectors_only: bool = False,
) -> dict[str, object]:
    """Compose the local Project summary with engine-owned vector statistics."""
    summary = await local_summary_async(
        root,
        include_previews=include_previews,
        scan_notes=not vectors_only,
    )
    vectors = await engine.indexing.vector_stats(scope, memory_project_id)
    summary["vectors"] = vectors.to_dict()
    try:
        config = await engine.config.read_raw_config(scope)
    except (OSError, ValueError):
        config = {}
    if config:
        summary["database_backend"] = config.get("database_backend", "sqlite")
    return summary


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
        engine = projects.engine
        scope = engine.scope_for_workspace(workspace)
        external = await projects.resolve_memory_id(workspace, project)
        if project.memory_project_id and project.memory_project_id != external:
            external = None
        stats = await _project_summary(
            engine,
            scope,
            access.root,
            external,
            include_previews=False,
            vectors_only=True,
        )
        return {
            "job": job,
            "vectors": stats["vectors"],
            "running": engine.runtime.is_running(scope),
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
        engine = projects.engine
        bindings = (
            await engine.registry.resolve_bindings(
                engine.scope_for_workspace(workspace), ready_roots
            )
            if ready_roots
            else {}
        )
        for entry, item, root, archived in prepared:
            if not archived and root is not None:
                binding = bindings.get(root)
                external = binding.external_id if binding else None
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
        engine = projects.engine
        scope = engine.scope_for_workspace(workspace)
        status = await engine.runtime.ensure_ready(scope)
        runtime: dict[str, object] = {"running": status.running}
        if status.reason:
            runtime["reason"] = status.reason
        if status.installing:
            runtime["installing"] = True
        root = access.root
        memory_project_id = (
            await projects.resolve_memory_id(workspace, project)
            if status.running
            else None
        )
        if project.memory_project_id and project.memory_project_id != memory_project_id:
            memory_project_id = None
        summary = await _project_summary(engine, scope, root, memory_project_id)
        return {
            **summary,
            "project": project_payload(project),
            "runtime": runtime,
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
    engine = projects.engine
    if engine.proxy is None:
        raise HTTPException(404, "Basic Memory route not found")
    if not engine.capabilities.supports_http_proxy:
        raise HTTPException(403, "Private engine required")
    scope = engine.scope_for_workspace(workspace)
    status = await engine.runtime.ensure_ready(scope)
    if not status.running:
        raise HTTPException(503, str(status.reason or "Basic Memory is unavailable"))

    memory_project_id = await projects.resolve_memory_id(workspace, project)
    if not memory_project_id or (
        project.memory_project_id and project.memory_project_id != memory_project_id
    ):
        raise HTTPException(409, "Project mapping needs synchronization")
    try:
        upstream = await engine.proxy.forward_project_request(
            scope,
            memory_project_id,
            method=request.method,
            path=path,
            query_params=[
                (k, v)
                for k, v in request.query_params.multi_items()
                if k != "project_id"
            ],
            headers={
                key: value
                for key, value in request.headers.items()
                if key.lower() not in {"host", "authorization", "content-length"}
            },
            body=await request.body(),
        )
    except EngineUnavailableError as error:
        if error.code == "proxy_unreachable":
            raise HTTPException(
                502, "Could not reach the workspace Basic Memory API"
            ) from error
        raise HTTPException(503, str(error) or "Basic Memory is unavailable") from error
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.media_type,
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
    engine = projects.engine
    scope = engine.scope_for_workspace(workspace)
    return {"running": await engine.runtime.restart(scope)}
