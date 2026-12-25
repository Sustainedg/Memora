"""Allowlisted Project operations. No proxy or implicit default."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from memora.api.dependencies import agents
from memora.api.notes import _http_note_error
from memora.application.agent_memory import (
    AgentMemory,
    EngineSwitchMaintenance,
)
from memora.application.projects import (
    ProjectNotFound,
    ProjectPathViolation,
    ProjectQuarantined,
    ProjectRegistryUnavailable,
    ProjectRenameBlocked,
    ProjectStorageMissing,
)
from memora.application.search import (
    IndexUnavailable,
    SemanticUnavailable,
)
from memora.domain.agents import (
    ActorContext,
    InvalidCredential,
    SearchMode,
)
from memora.infrastructure.notes.filesystem import (
    NoteAlreadyExists,
    NoteConflict,
    NoteNotFound,
    NotePathInvalid,
)
from memora.schemas import ScopedSearch

router = APIRouter(prefix="/api/agent/v1/projects", tags=["Agent memory"])
agent_bearer = HTTPBearer(auto_error=False, scheme_name="AgentBearer")


class CreateNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=2_000_000)


class UpdateNote(CreateNote):
    expected_sha256: str = Field(pattern="^[0-9a-f]{64}$")


async def identity(
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(agent_bearer),
) -> ActorContext:
    response.headers["Cache-Control"] = "no-store"
    try:
        actor = await agents.authenticate(
            credentials.credentials if credentials else ""
        )
    except InvalidCredential as error:
        raise HTTPException(
            401, "Invalid Agent credential", headers={"WWW-Authenticate": "Bearer"}
        ) from error
    if request.query_params.keys() & {
        "agent_id",
        "workspace_id",
        "project_id",
        "project_ids",
        "all_projects",
        "default_project",
        "memory_project_id",
    }:
        raise HTTPException(422, "Unexpected scope")
    return actor


@asynccontextmanager
async def memory_errors() -> AsyncIterator[None]:
    try:
        yield
    except ProjectNotFound as error:
        raise HTTPException(404, "Project not found") from error
    except (NoteNotFound, NoteAlreadyExists, NoteConflict, NotePathInvalid) as error:
        _http_note_error(error)
    except ProjectRegistryUnavailable as error:
        raise HTTPException(409, "Project mapping needs synchronization") from error
    except ProjectRenameBlocked as error:
        raise HTTPException(409, "Project migration needs resolution") from error
    except EngineSwitchMaintenance as error:
        raise HTTPException(
            409, "Engine switch maintenance in progress; writes are paused"
        ) from error
    except SemanticUnavailable as error:
        raise HTTPException(
            503,
            "Semantic search unavailable. Check runtime, embedding model and vector index.",
        ) from error
    except IndexUnavailable as error:
        raise HTTPException(503, "Index unavailable") from error
    except ProjectQuarantined as error:
        raise HTTPException(503, "Project directory is quarantined") from error
    except (ProjectPathViolation, ProjectStorageMissing, OSError) as error:
        raise HTTPException(503, "Project storage unavailable") from error


async def memory(actor: ActorContext = Depends(identity)) -> AsyncIterator[AgentMemory]:
    async with memory_errors():
        yield AgentMemory(agents, actor)


@router.get("")
async def discover(store: AgentMemory = Depends(memory)) -> list[dict[str, str]]:
    return await store.discover()


@router.get("/{project_id}/notes")
async def notes(
    project_id: str, store: AgentMemory = Depends(memory)
) -> list[dict[str, str]]:
    return await store.notes(project_id)


@router.post("/search")
async def search_projects(
    data: ScopedSearch, store: AgentMemory = Depends(memory)
) -> list[dict[str, str]]:
    return await store.search_projects(data.project_ids, data.q, data.mode)


@router.get("/{project_id}/search")
async def search(
    project_id: str,
    q: str = Query(min_length=1, max_length=256, pattern=r"\S"),
    mode: SearchMode = "local",
    store: AgentMemory = Depends(memory),
) -> list[dict[str, str]]:
    return await store.search(project_id, q, mode)


@router.get("/{project_id}/graph")
async def graph(
    project_id: str, store: AgentMemory = Depends(memory)
) -> dict[str, list[dict[str, object]]]:
    return await store.graph(project_id)


@router.get("/{project_id}/notes/{path:path}")
async def read(
    project_id: str, path: str, store: AgentMemory = Depends(memory)
) -> dict[str, str]:
    return await store.read(project_id, path)


@router.post("/{project_id}/notes", status_code=201)
async def create(
    project_id: str,
    data: CreateNote,
    path: str = Query(min_length=1, max_length=1024),
    store: AgentMemory = Depends(memory),
) -> dict[str, str]:
    return await store.create(project_id, path, data.content)


@router.put("/{project_id}/notes/{path:path}")
async def update(
    project_id: str,
    path: str,
    data: UpdateNote,
    store: AgentMemory = Depends(memory),
) -> dict[str, str]:
    return await store.update(project_id, path, data.content, data.expected_sha256)


@router.delete("/{project_id}/notes/{path:path}", status_code=204)
async def delete(
    project_id: str,
    path: str,
    expected_sha256: str = Query(pattern="^[0-9a-f]{64}$"),
    store: AgentMemory = Depends(memory),
) -> None:
    await store.delete(project_id, path, expected_sha256)


def _download(data: bytes) -> Response:
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{project_id}/export")
async def export_note(
    project_id: str, path: str, store: AgentMemory = Depends(memory)
) -> Response:
    return _download(await store.export(project_id, path))


@router.get("/{project_id}/attachments/{path:path}")
async def attachment(
    project_id: str, path: str, store: AgentMemory = Depends(memory)
) -> Response:
    return _download(await store.attachment(project_id, path))
