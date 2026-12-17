"""Owner control plane and per-request Agent authentication."""

import asyncio
import hashlib
import secrets
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basic_memory_platform.application.projects import (
    ProjectNotFound,
    ProjectPathViolation,
    ProjectService,
)
from basic_memory_platform.domain.agents import (
    ActorContext,
    AgentAction,
    AgentConflict,
    InvalidCredential,
)
from basic_memory_platform.infrastructure.db.models import (
    Agent,
    AgentCredential,
    AuditEvent,
    Project,
    Workspace,
)

Operation = Literal["enable", "disable", "issue", "rotate", "revoke"]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and not value.tzinfo else value


def _binding(workspace_id: str) -> Select[tuple[Agent, Project]]:
    return (
        select(Agent, Project)
        .join(Project, Project.owner_agent_id == Agent.id)
        .where(
            Agent.workspace_id == workspace_id,
            Project.workspace_id == workspace_id,
            Project.visibility == "agent_private",
        )
    )


class AgentService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], projects: ProjectService
    ) -> None:
        self.sessions = sessions
        self.projects = projects

    async def list_agents(self, workspace: Workspace) -> list[dict[str, object]]:
        async with self.sessions() as session:
            rows = await session.execute(
                _binding(workspace.id).order_by(Agent.created_at, Agent.id)
            )
            credentials: dict[str, list[dict[str, object]]] = {}
            for key in await session.scalars(
                select(AgentCredential)
                .join(Agent)
                .where(
                    Agent.workspace_id == workspace.id,
                    AgentCredential.revoked_at.is_(None),
                )
                .order_by(AgentCredential.created_at)
            ):
                credentials.setdefault(key.agent_id, []).append(
                    dict(
                        id=key.id,
                        key_prefix=key.key_prefix,
                        expires_at=_utc(key.expires_at),
                        last_used_at=_utc(key.last_used_at),
                    )
                )
            return [
                dict(
                    id=a.id,
                    name=a.name,
                    status=a.status,
                    project_id=p.id,
                    project_state=p.state,
                    credentials=credentials.get(a.id, []),
                )
                for a, p in rows
            ]

    async def manage(
        self,
        workspace: Workspace,
        agent_id: str,
        operation: Operation,
        credential_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> dict[str, str]:
        async with self.projects.lock(workspace), self.sessions() as session:
            row = (
                await session.execute(
                    _binding(workspace.id).where(Agent.id == agent_id)
                )
            ).one_or_none()
            if not row:
                raise ProjectNotFound
            agent, project = row
            now = datetime.now(UTC)
            result = {"id": agent.id}
            if operation == "disable":
                agent.status = "disabled"
                agent.disabled_at = agent.disabled_at or now
                await session.execute(
                    update(AgentCredential)
                    .where(
                        AgentCredential.agent_id == agent.id,
                        AgentCredential.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
            elif project.state != "active":
                raise AgentConflict
            elif operation == "enable":
                try:
                    root = await self.projects.project_root(workspace, project)
                    if not await asyncio.to_thread(root.is_dir):
                        raise AgentConflict
                except (OSError, ProjectPathViolation) as error:
                    raise AgentConflict from error
                agent.status = "active"
                agent.disabled_at = None
            elif agent.status != "active":
                raise AgentConflict
            else:
                if operation in ("rotate", "revoke"):
                    old = await session.scalar(
                        select(AgentCredential).where(
                            AgentCredential.agent_id == agent.id,
                            AgentCredential.id == credential_id,
                            AgentCredential.revoked_at.is_(None),
                        )
                    )
                    if not old:
                        raise ProjectNotFound
                    if operation == "rotate" and expires_at is None:
                        expires_at = _utc(old.expires_at)
                    old.revoked_at = now
                if operation in ("issue", "rotate"):
                    if expires_at and expires_at <= now:
                        raise AgentConflict
                    prefix = "mma_" + secrets.token_hex(12)
                    token = prefix + "." + secrets.token_urlsafe(32)
                    key = AgentCredential(
                        agent_id=agent.id,
                        key_prefix=prefix,
                        secret_hash=_digest(token),
                        expires_at=expires_at,
                    )
                    session.add(key)
                    await session.flush()
                    result.update(credential_id=key.id, token=token)
            session.add(
                AuditEvent(
                    workspace_id=workspace.id,
                    actor_id=workspace.owner_id,
                    actor_type="user",
                    project_id=project.id,
                    action="agent." + operation,
                    result="success",
                )
            )
            await session.commit()
            return result

    async def authenticate(self, token: str) -> ActorContext:
        prefix = token.partition(".")[0]
        if not prefix.startswith("mma_") or len(prefix) != 28 or len(token) != 72:
            raise InvalidCredential
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(AgentCredential, Agent)
                    .join(Agent)
                    .where(
                        AgentCredential.key_prefix == prefix,
                        AgentCredential.revoked_at.is_(None),
                        Agent.status == "active",
                    )
                )
            ).one_or_none()
            if not row:
                raise InvalidCredential
            key, agent = row
            now = datetime.now(UTC)
            expiry = _utc(key.expires_at)
            if (expiry and expiry <= now) or not secrets.compare_digest(
                key.secret_hash, _digest(token)
            ):
                raise InvalidCredential
            key.last_used_at = now
            await session.commit()
            return ActorContext(agent.workspace_id, agent.id)

    async def authorize(
        self, actor: ActorContext, project_id: str | None, action: AgentAction
    ) -> tuple[Workspace, Project]:
        query = (
            _binding(actor.workspace_id)
            .add_columns(Workspace)
            .join(Workspace, Workspace.id == Agent.workspace_id)
            .where(
                Agent.status == "active",
                Agent.id == actor.agent_id,
                Project.state == "active",
            )
        )
        if not isinstance(action, AgentAction) or (
            project_id is None and action != AgentAction.LIST
        ):
            raise ProjectNotFound
        if project_id is not None:
            try:
                query = query.where(Project.id == str(UUID(project_id)))
            except ValueError as error:
                raise ProjectNotFound from error
        async with self.sessions() as session:
            row = (await session.execute(query)).one_or_none()
            if not row:
                raise ProjectNotFound
            return row.Workspace, row.Project

    async def audit(
        self, actor: ActorContext, project: Project, action: AgentAction, result: str
    ) -> None:
        async with self.sessions() as session:
            session.add(
                AuditEvent(
                    workspace_id=actor.workspace_id,
                    actor_id=actor.agent_id,
                    actor_type="agent",
                    project_id=project.id,
                    action=action.value,
                    result=result,
                )
            )
            await session.commit()
