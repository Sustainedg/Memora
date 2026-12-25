"""Human-only Agent lifecycle and credential endpoints."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from memora.api.dependencies import agents, projects
from memora.api.projects import _raise_project_error
from memora.application.agents import Operation
from memora.application.projects import (
    ProjectNameConflict,
    ProjectNotFound,
    ProjectPathViolation,
)
from memora.auth import authenticated_user, user_workspace
from memora.domain.agents import AgentConflict
from memora.infrastructure.db.models import User
from memora.manager import switch_maintenance_active

router = APIRouter(prefix="/api/workspace/agents", tags=["Agent management"])


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    request_id: UUID


class CredentialOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_at: AwareDatetime | None = None


@router.get("")
async def list_agents(
    user: User = Depends(authenticated_user),
) -> list[dict[str, object]]:
    return await agents.list_agents(await user_workspace(user))


@router.post("", status_code=201)
async def create_agent(
    data: AgentCreate, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    if switch_maintenance_active():
        raise HTTPException(409, "引擎切换维护中，暂不接受写入，请稍后重试")
    try:
        project = await projects.create(
            await user_workspace(user), data.name, agent_request=str(data.request_id)
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (ProjectNameConflict, ProjectPathViolation) as error:
        _raise_project_error(error)
    return {"id": str(project.owner_agent_id), "project_id": project.id}


async def _manage(
    user: User,
    agent_id: UUID,
    operation: Operation,
    credential_id: UUID | None = None,
    options: CredentialOptions | None = None,
) -> dict[str, str]:
    try:
        return await agents.manage(
            await user_workspace(user),
            str(agent_id),
            operation,
            str(credential_id) if credential_id else None,
            options.expires_at if options else None,
        )
    except ProjectNotFound as error:
        raise HTTPException(404, "Agent or credential not found") from error
    except AgentConflict as error:
        raise HTTPException(409, "请检查 Agent、项目状态和凭证有效期") from error


@router.post("/{agent_id}/credentials", status_code=201)
async def issue(
    agent_id: UUID,
    response: Response,
    options: CredentialOptions | None = None,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return await _manage(user, agent_id, "issue", options=options)


@router.post("/{agent_id}/credentials/{credential_id}/rotate")
async def rotate(
    agent_id: UUID,
    credential_id: UUID,
    response: Response,
    options: CredentialOptions | None = None,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return await _manage(user, agent_id, "rotate", credential_id, options)


@router.delete("/{agent_id}/credentials/{credential_id}")
async def revoke(
    agent_id: UUID, credential_id: UUID, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    return await _manage(user, agent_id, "revoke", credential_id)


@router.post("/{agent_id}/{operation}")
async def change_status(
    agent_id: UUID,
    operation: Literal["enable", "disable"],
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    return await _manage(user, agent_id, operation)
