"""Shared application services injected by HTTP routers."""

from datetime import UTC
from pathlib import Path

from fastapi import HTTPException

from basic_memory_platform.application.projects import (
    ProjectNotFound,
    ProjectPathViolation,
    ProjectRegistryUnavailable,
    ProjectService,
)
from basic_memory_platform.infrastructure.db.models import Project, Workspace
from basic_memory_platform.infrastructure.db.session import DATA_ROOT, sessions
from basic_memory_platform.manager import ensure_api_server

projects = ProjectService(sessions, DATA_ROOT, ensure_api_server)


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
    }
