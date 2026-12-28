"""Thin HTTP routes for human-owned Project lifecycle operations."""

from typing import Literal, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from memora.api.dependencies import MISSING_DIRECTORY_HINT, agents, project_payload
from memora.api.dependencies import projects as project_service
from memora.application.projects import (
    AgentActive,
    DefaultProjectConflict,
    ProjectNameConflict,
    ProjectNotFound,
    ProjectPathViolation,
    ProjectQuarantined,
    ProjectRegistryUnavailable,
    ProjectRenameBlocked,
    ProjectRenameUnsupported,
    ProjectStorageMissing,
    ProjectTargetOccupied,
    ProjectVersionConflict,
)
from memora.application.search import (
    IndexUnavailable,
    SemanticUnavailable,
    indexed_search,
)
from memora.auth import authenticated_user, user_workspace
from memora.domain.agents import AgentConflict
from memora.infrastructure.db.models import Project, User
from memora.schemas import (
    ProjectCreate,
    ProjectListItem,
    ProjectReassociate,
    ProjectReassociationCandidates,
    ProjectRename,
    ProjectResponse,
    ScopedSearch,
)

router = APIRouter(prefix="/api/workspace/projects", tags=["projects"])


def _reject_switch_maintenance() -> None:
    if project_service.engine.runtime.is_switch_maintenance_active():
        raise HTTPException(409, "引擎切换维护中，暂不接受写入，请稍后重试")


def _response(project: Project) -> ProjectResponse:
    return ProjectResponse.model_validate(project_payload(project))


def _raise_project_error(
    error: ProjectNotFound
    | ProjectNameConflict
    | ProjectTargetOccupied
    | ProjectVersionConflict
    | ProjectRenameBlocked
    | ProjectRenameUnsupported
    | ProjectStorageMissing
    | DefaultProjectConflict
    | ProjectPathViolation
    | ProjectRegistryUnavailable,
) -> NoReturn:
    if isinstance(error, ProjectNotFound):
        raise HTTPException(404, "Project not found") from error
    if isinstance(error, ProjectVersionConflict):
        raise HTTPException(409, "项目版本已变化，请刷新后重试") from error
    if isinstance(error, ProjectRenameBlocked):
        raise HTTPException(409, "项目迁移任务需要处理后再重试") from error
    if isinstance(error, ProjectQuarantined):
        raise HTTPException(
            409, "项目目录已被替换并隔离，请通过重新关联恢复原始目录"
        ) from error
    if isinstance(error, ProjectStorageMissing):
        raise HTTPException(409, MISSING_DIRECTORY_HINT) from error
    if isinstance(error, ProjectRenameUnsupported):
        raise HTTPException(
            409, "当前文件系统不支持原子排他改名，项目未移动，请检查文件系统能力"
        ) from error
    if isinstance(error, ProjectTargetOccupied):
        raise HTTPException(409, "目标名称或目录已被占用") from error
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


@router.get("", response_model=list[ProjectListItem])
async def list_projects(
    response: Response,
    user: User = Depends(authenticated_user),
) -> list[ProjectListItem]:
    response.headers["Cache-Control"] = "no-store"
    workspace = await user_workspace(user)
    result = []
    for item in await project_service.list_active(workspace):
        try:
            async with project_service.inspect_active(workspace, item.id) as (
                current,
                root,
            ):
                result.append(
                    ProjectListItem(
                        **project_payload(current), available=root is not None
                    )
                )
        except ProjectNotFound:
            continue
    return result


@router.post("/search")
async def search_projects(
    data: ScopedSearch, response: Response, user: User = Depends(authenticated_user)
) -> list[dict[str, str]]:
    workspace = await user_workspace(user)
    response.headers["Cache-Control"] = "no-store"
    try:
        authorized = await project_service.owner_search_scope(
            workspace, data.project_ids
        )
        async with project_service.project_gates([item.id for item in authorized]):
            authorized = await project_service.owner_search_scope(
                workspace, data.project_ids
            )
            if any(
                [
                    item.id
                    for item in authorized
                    if await project_service.rename_task_pending(item.id)
                ]
            ):
                raise ProjectRenameBlocked
            return await indexed_search(
                project_service,
                workspace,
                authorized,
                data.q,
                data.mode,
                scoped=True,
            )
    except ProjectNotFound as error:
        raise HTTPException(404, "所选项目已不可用，请刷新项目列表") from error
    except ProjectStorageMissing as error:
        _raise_project_error(error)
    except ProjectRenameBlocked as error:
        raise HTTPException(409, "项目迁移任务需要处理后再重试") from error
    except ProjectRegistryUnavailable as error:
        raise HTTPException(409, "请先在版本管理中同步所选项目") from error
    except SemanticUnavailable as error:
        raise HTTPException(
            503, "语义检索不可用，请检查引擎、嵌入模型和向量索引"
        ) from error
    except (IndexUnavailable, ProjectPathViolation, OSError) as error:
        raise HTTPException(503, "项目索引不可用，请检查引擎状态") from error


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
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return _response(
            await project_service.create(
                workspace, data.name, data.request_id, shared=data.shared
            )
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (
        ProjectNameConflict,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.patch("/{project_id}/name", response_model=ProjectResponse)
async def rename_project(
    project_id: str,
    data: ProjectRename,
    user: User = Depends(authenticated_user),
) -> ProjectResponse:
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return _response(
            await project_service.rename(
                workspace,
                project_id,
                data.name,
                move_directory=data.move_directory,
                expected_version=data.expected_version,
                request_id=data.request_id,
            )
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (
        ProjectNotFound,
        ProjectNameConflict,
        ProjectTargetOccupied,
        ProjectVersionConflict,
        ProjectRenameBlocked,
        ProjectRenameUnsupported,
        ProjectQuarantined,
        ProjectStorageMissing,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.get(
    "/{project_id}/reassociation-candidates",
    response_model=ProjectReassociationCandidates,
)
async def reassociation_candidates(
    project_id: str,
    response: Response,
    user: User = Depends(authenticated_user),
) -> ProjectReassociationCandidates:
    workspace = await user_workspace(user)
    response.headers["Cache-Control"] = "no-store"
    try:
        return ProjectReassociationCandidates(
            candidates=await project_service.reassociation_candidates(
                workspace, project_id
            )
        )
    except (
        ProjectNotFound,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.post("/{project_id}/reassociate", response_model=ProjectResponse)
async def reassociate_project(
    project_id: str,
    data: ProjectReassociate,
    user: User = Depends(authenticated_user),
) -> ProjectResponse:
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return _response(
            await project_service.reassociate(
                workspace,
                project_id,
                data.candidate_id,
                expected_version=data.expected_version,
                request_id=data.request_id,
            )
        )
    except ProjectRenameBlocked as error:
        raise HTTPException(
            409, "候选目录已失效或项目状态已变化，请重新查找候选或处理未决迁移后重试"
        ) from error
    except (
        ProjectNotFound,
        ProjectVersionConflict,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.put("/{project_id}/default", response_model=ProjectResponse)
async def set_default_project(
    project_id: str, user: User = Depends(authenticated_user)
) -> ProjectResponse:
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return _response(await project_service.set_default(workspace, project_id))
    except (
        ProjectNotFound,
        ProjectRenameBlocked,
        ProjectStorageMissing,
        ProjectPathViolation,
        ProjectRegistryUnavailable,
    ) as error:
        _raise_project_error(error)


@router.delete("/{project_id}")
async def delete_project(
    project_id: str, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    _reject_switch_maintenance()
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
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return _response(await project_service.restore(workspace, project_id))
    except ProjectQuarantined as error:
        raise HTTPException(
            409, "Project directory was replaced and is quarantined"
        ) from error
    except ProjectStorageMissing as error:
        raise HTTPException(409, "Original project directory is missing") from error
    except (ProjectNotFound, ProjectPathViolation, ProjectRegistryUnavailable) as error:
        _raise_project_error(error)


@router.post("/sync")
async def sync_registry(user: User = Depends(authenticated_user)) -> dict[str, bool]:
    _reject_switch_maintenance()
    workspace = await user_workspace(user)
    try:
        return {"synced": await project_service.synchronize(workspace)}
    except ProjectQuarantined as error:
        raise HTTPException(
            409, "Project directory was replaced and is quarantined"
        ) from error
    except ProjectStorageMissing as error:
        # The workspace stays pending; the user can restore the directory.
        raise HTTPException(409, "Original project directory is missing") from error
    except ProjectRegistryUnavailable as error:
        _raise_project_error(error)


class MemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0, strict=True)
    access: Literal["none", "read", "write", "delete"]


@router.get("/{project_id}/members")
async def members(
    project_id: UUID, user: User = Depends(authenticated_user)
) -> dict[str, object]:
    try:
        return await agents.members(await user_workspace(user), str(project_id))
    except ProjectNotFound as error:
        _raise_project_error(error)


@router.put("/{project_id}/members/{agent_id}", status_code=204)
async def set_member(
    project_id: UUID,
    agent_id: UUID,
    data: MemberChange,
    user: User = Depends(authenticated_user),
) -> None:
    try:
        await agents.set_member(
            await user_workspace(user),
            str(project_id),
            str(agent_id),
            data.access,
            data.version,
        )
    except ProjectNotFound as error:
        _raise_project_error(error)
    except AgentConflict as error:
        raise HTTPException(409, "成员权限已变化，请刷新后重试") from error
