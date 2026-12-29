"""Administrator-only runtime management and platform overview routes."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select

from memora import __version__
from memora.api.dependencies import projects as project_service
from memora.api.workspace import RebuildRequest
from memora.application.engine_preflight import (
    CompatibilityStore,
    EnginePreflightService,
)
from memora.application.indexing import IndexBusy, IndexJob
from memora.application.installations import (
    Installation,
    InstallationBusy,
    InstallationNotCancellable,
    InstallationService,
    should_auto_sync_engine,
)
from memora.application.projects import ProjectNotFound
from memora.auth import administrator
from memora.domain.engine import VectorStats
from memora.infrastructure.db.models import Project, User, Workspace
from memora.infrastructure.db.session import DATA_ROOT, sessions
from memora.infrastructure.notes.local_views import local_summary_async
from memora.infrastructure.runtime.environments import (
    environment_status,
    pinned_engine_version,
)
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    shared_scope,
)
from memora.infrastructure.runtime.packages import installation_status

router = APIRouter(prefix="/api", tags=["platform administration"])


@router.get("/installation")
async def installation(
    response: Response,
    _: User = Depends(administrator),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return await installation_status(DATA_ROOT)


def _service(request: Request) -> InstallationService:
    return request.app.state.installations


@router.get("/installation/job")
async def job_status(
    response: Response,
    service: InstallationService = Depends(_service),
    _: User = Depends(administrator),
) -> Installation | None:
    response.headers["Cache-Control"] = "no-store"
    return service.current


@router.get("/installation/local")
async def local_version(
    response: Response,
    _: User = Depends(administrator),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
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
    scoped_projects: list[tuple[Workspace, Project]] = []
    for project in projects:
        workspace = workspaces_by_id.get(project.workspace_id)
        if workspace is None:
            continue
        scoped_projects.append((workspace, project))
    limit = asyncio.Semaphore(4)

    async def counts(
        workspace: Workspace, project: Project
    ) -> dict[str, object] | None:
        try:
            async with (
                limit,
                project_service.inspect_active(workspace, project.id) as (
                    current,
                    root,
                ),
            ):
                if root is None:
                    return None
                summary = await local_summary_async(
                    root, include_previews=False, scan_notes=True
                )
                engine = project_service.engine
                scope = engine.scope_for_workspace(workspace)
                summary["vectors"] = (
                    await engine.indexing.vector_stats(scope, current.memory_project_id)
                ).to_dict()
                return summary
        except (ProjectNotFound, OSError):
            return None

    raw_summaries = await asyncio.gather(*(counts(*item) for item in scoped_projects))
    summaries = [summary for summary in raw_summaries if summary is not None]
    installation = await installation_status(DATA_ROOT, local_only=True)
    environment = await asyncio.to_thread(environment_status, DATA_ROOT)
    pinned = pinned_engine_version()
    installation = {
        **installation,
        "pinned_version": pinned,
        "sync_required": bool(environment.get("sync_required")),
        "environment": environment,
        "maintenance": project_service.engine.runtime.is_switch_maintenance_active(),
    }

    vector_counts = {"total": 0, "ready": 0, "pending": 0}
    unknown = len(summaries) != len(projects)
    for summary in summaries:
        vectors = summary.get("vectors")
        if not isinstance(vectors, dict) or not vectors.get("available", False):
            # A missing statistic is unknown, never a fabricated zero.
            unknown = True
            continue
        for key in vector_counts:
            vector_counts[key] += int(vectors.get(key) or 0)

    return {
        "users": user_count,
        "workspaces": len(workspaces),
        "projects": len(projects),
        "unavailable_projects": len(projects) - len(summaries),
        "notes": (
            None
            if any(summary.get("notes") is None for summary in summaries)
            else sum(int(summary["notes"]) for summary in summaries)
        ),
        "storage_bytes": sum(
            int(summary.get("storage_bytes") or 0) for summary in summaries
        ),
        "vectors": (
            VectorStats.unknown().to_dict()
            if unknown
            else VectorStats.known(
                vector_counts["total"], vector_counts["ready"]
            ).to_dict()
        ),
        "basic_memory": installation,
    }


@router.post("/installation/cancel")
async def cancel_installation(
    response: Response,
    service: InstallationService = Depends(_service),
    _: User = Depends(administrator),
) -> Installation:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await service.cancel()
    except InstallationNotCancellable as error:
        raise HTTPException(409, "Installation cannot be cancelled") from error


@router.post("/installation/{action}", status_code=202)
async def start_installation(
    action: Literal["install", "upgrade"],
    _: User = Depends(administrator),
    service: InstallationService = Depends(_service),
    version: str | None = Query(
        None, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32
    ),
    idempotency_header: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
    ),
    idempotency_query: str | None = Query(
        default=None,
        alias="idempotency_key",
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
    ),
    request_id: str | None = Query(
        default=None,
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
    ),
) -> Installation:
    idempotency_key = idempotency_header or idempotency_query or request_id
    pinned = pinned_engine_version()
    if version is not None and version != pinned:
        raise HTTPException(422, "引擎版本由平台锁定，仅支持同步当前受支持版本。")
    try:
        return await service.start(action, pinned, idempotency_key)
    except InstallationBusy as error:
        raise HTTPException(409, "Installation already in progress") from error
    except OSError as error:
        raise HTTPException(503, "Cannot save installation state") from error


def _shared_scope(_: User = Depends(administrator)) -> SharedEngine:
    if not shared_engine():
        raise HTTPException(404, "Shared engine disabled")
    return shared_scope(DATA_ROOT)


@router.get("/admin/engine/vector-job")
async def shared_status(
    request: Request, response: Response, scope: SharedEngine = Depends(_shared_scope)
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    engine = project_service.engine
    return {
        "job": await request.app.state.indexing.current(scope),
        "running": engine.runtime.is_running(engine.shared_scope()),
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


@router.get("/admin/engine/compatibility")
async def engine_compatibility(
    response: Response,
    _: User = Depends(administrator),
) -> dict[str, object]:
    """Verified engine compatibility evidence, never absolute paths or secrets."""
    response.headers["Cache-Control"] = "no-store"
    try:
        records = await asyncio.to_thread(CompatibilityStore(DATA_ROOT).records)
    except ValueError:
        # Corrupt evidence is reported as invalid instead of being guessed at.
        return {"records": [], "invalid": True}
    return {
        "records": [record.model_dump(mode="json") for record in records],
        "invalid": False,
    }


@router.get("/admin/engine/status")
async def engine_status(
    response: Response,
    service: InstallationService = Depends(_service),
    _: User = Depends(administrator),
) -> dict[str, object]:
    """Current engine environment and switch maintenance state (read-only)."""
    response.headers["Cache-Control"] = "no-store"
    local = await installation_status(DATA_ROOT, local_only=True)
    environment = await asyncio.to_thread(environment_status, DATA_ROOT)
    pinned = pinned_engine_version()
    try:
        context = await asyncio.to_thread(
            EnginePreflightService(DATA_ROOT).compatibility_context
        )
    except Exception:  # noqa: BLE001 - the page must stay usable when storage is odd
        context = {
            "platform_version": __version__,
            "mode": "shared" if shared_engine() else "isolated",
            "database": "unknown",
            "os": "unknown",
            "feature_config": {},
        }
    capabilities = project_service.engine.capabilities
    return {
        "installed_version": local.get("version"),
        "pinned_version": pinned,
        "sync_required": bool(environment.get("sync_required")),
        "auto_sync_enabled": should_auto_sync_engine(),
        "selection_error": local.get("selection_error"),
        "environment": environment,
        "maintenance": project_service.engine.runtime.is_switch_maintenance_active(),
        "context": context,
        "candidate_hint": "PyPI 可安装列表不等于已验证列表",
        "job_id": service.current.id if service.current else None,
        "engine": {
            "id": capabilities.engine_id,
            "display_name": capabilities.display_name,
            "capabilities": {
                "modes": sorted(
                    str(mode.value if hasattr(mode, "value") else mode)
                    for mode in capabilities.modes
                ),
                "search_modes": sorted(str(mode) for mode in capabilities.search_modes),
                "supports_vector_reindex": capabilities.supports_vector_reindex,
                "supports_embedding_check": capabilities.supports_embedding_check,
                "supports_runtime_restart": capabilities.supports_runtime_restart,
                "supports_managed_upgrades": capabilities.supports_managed_upgrades,
                "supports_http_proxy": capabilities.supports_http_proxy,
            },
        },
    }
