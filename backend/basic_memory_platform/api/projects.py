"""Thin HTTP routes for human-owned Project lifecycle operations."""

from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException

from basic_memory_platform.api.dependencies import project_payload
from basic_memory_platform.api.dependencies import projects as project_service
from basic_memory_platform.application.projects import (
    AgentActive,
    DefaultProjectConflict,
    ProjectNameConflict,
    ProjectNotFound,
    ProjectPathViolation,
    ProjectRegistryUnavailable,
    ProjectStorageMissing,
)
from basic_memory_platform.auth import authenticated_user, user_workspace
from basic_memory_platform.infrastructure.db.models import Project, User
from basic_memory_platform.schemas import ProjectCreate, ProjectResponse

router = APIRouter(prefix="/api/workspace/projects", tags=["projects"])


def _response(project: Project) -> ProjectResponse:
    return ProjectResponse.model_validate(project_payload(project))


def _raise_project_error(
    error: ProjectNotFound
    | ProjectNameConflict
    | DefaultProjectConflict
    | ProjectPathViolation
    | ProjectRegistryUnavailable,
) -> NoReturn:
    if isinstance(error, ProjectNotFound):
        raise HTTPException(404, "Project not found") from error
    if isinstance(error, ProjectNameConflict):
        raise HTTPException(409, "同名项目已存在") from error
    if isinstance(error, DefaultProjectConflict):
        raise HTTPException(
            409, "请先将其他项目设为默认项目，再删除当前项目"
        ) from error
    if isinstance(error, ProjectPathViolation):
        raise HTTPException(
            500, "Project storage is outside its owning workspace"
        ) from error
    if isinstance(error, ProjectRegistryUnavailable):
        raise HTTPException(
            503, "Could not synchronize the Basic Memory project registry"
        ) from error
    raise error


@router.get("", response_model=list[ProjectResponse])
async def list_projects(
    user: User = Depends(authenticated_user),
) -> list[ProjectResponse]:
    workspace = await user_workspace(user)
    try:
        return [
            _response(item) for item in await project_service.list_active(workspace)
        ]
    except (ProjectPathViolation, ProjectRegistryUnavailable) as error:
        _raise_project_error(error)


@router.get("/archived", response_model=list[ProjectResponse])
async def list_archived_projects(
    user: User = Depends(authenticated_user),
) -> list[ProjectResponse]:
    workspace = await user_workspace(user)
    return [_response(item) for item in await project_service.list_archived(workspace)]


@router.post("", response_model=ProjectResponse, status_code=201)
async def create_project(
    data: ProjectCreate, user: User = Depends(authenticated_user)
) -> ProjectResponse:
    workspace = await user_workspace(user)
    try:
        return _response(
            await project_service.create(workspace, data.name, data.request_id)
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (
        ProjectNameConflict,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.put("/{project_id}/default", response_model=ProjectResponse)
async def set_default_project(
    project_id: str, user: User = Depends(authenticated_user)
) -> ProjectResponse:
    workspace = await user_workspace(user)
    try:
        return _response(await project_service.set_default(workspace, project_id))
    except (ProjectNotFound, ProjectPathViolation, ProjectRegistryUnavailable) as error:
        _raise_project_error(error)


@router.delete("/{project_id}")
async def delete_project(
    project_id: str, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        await project_service.delete(workspace, project_id)
    except AgentActive as error:
        raise HTTPException(409, "请先禁用所属 Agent 再归档项目") from error
    except (
        ProjectNotFound,
        DefaultProjectConflict,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)
    return {"status": "deleted", "files": "preserved"}


@router.post("/{project_id}/restore", response_model=ProjectResponse)
async def restore_project(
    project_id: str, user: User = Depends(authenticated_user)
) -> ProjectResponse:
    workspace = await user_workspace(user)
    try:
        return _response(await project_service.restore(workspace, project_id))
    except ProjectStorageMissing as error:
        raise HTTPException(409, "Original project directory is missing") from error
    except (ProjectNotFound, ProjectPathViolation, ProjectRegistryUnavailable) as error:
        _raise_project_error(error)


@router.post("/sync")
async def sync_registry(user: User = Depends(authenticated_user)) -> dict[str, bool]:
    workspace = await user_workspace(user)
    try:
        return {"synced": await project_service.synchronize(workspace)}
    except ProjectRegistryUnavailable as error:
        _raise_project_error(error)
