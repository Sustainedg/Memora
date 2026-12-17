"""Administrator-only runtime management and platform overview routes."""

import asyncio
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from basic_memory_platform.api.dependencies import project_root
from basic_memory_platform.auth import administrator, authenticated_user
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace
from basic_memory_platform.infrastructure.db.session import DATA_ROOT, sessions
from basic_memory_platform.manager import (
    install_or_upgrade,
    installation_status,
)
from basic_memory_platform.workspace import workspace_summary

router = APIRouter(prefix="/api", tags=["platform administration"])


@router.get("/installation")
async def installation(_: User = Depends(authenticated_user)) -> dict[str, object]:
    try:
        return await installation_status(DATA_ROOT)
    except httpx.HTTPError as error:
        raise HTTPException(
            502, "Could not reach PyPI to check Basic Memory updates"
        ) from error


@router.get("/admin/overview")
async def platform_overview(
    _: User = Depends(administrator),
) -> dict[str, object]:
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
    summaries = await asyncio.gather(
        *(
            workspace_summary(
                Path(workspace.data_dir),
                root,
                project.memory_project_id,
            )
            for workspace, project, root in scoped_projects
        )
    )
    try:
        installation = await installation_status(DATA_ROOT)
    except httpx.HTTPError:
        installation = {"installed": False, "error": "Could not reach PyPI"}

    vector_counts = {"total": 0, "ready": 0, "pending": 0}
    for summary in summaries:
        vectors = summary.get("vectors")
        if isinstance(vectors, dict):
            for key in vector_counts:
                vector_counts[key] += int(vectors.get(key, 0))

    return {
        "users": user_count,
        "workspaces": len(workspaces),
        "notes": sum(int(summary.get("notes", 0)) for summary in summaries),
        "storage_bytes": sum(
            int(summary.get("storage_bytes", 0)) for summary in summaries
        ),
        "vectors": vector_counts,
        "basic_memory": installation,
    }


@router.post("/installation/install")
async def install(_: User = Depends(administrator)) -> dict[str, str]:
    try:
        return await install_or_upgrade(DATA_ROOT, upgrade=False)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error


@router.post("/installation/upgrade")
async def upgrade(_: User = Depends(administrator)) -> dict[str, str]:
    try:
        return await install_or_upgrade(DATA_ROOT, upgrade=True)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error
