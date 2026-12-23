"""Human note routes; authorization is resolved before entering the file adapter."""

from asyncio import to_thread
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException

from memora.api.dependencies import Action, project_access, projects
from memora.auth import authenticated_user
from memora.infrastructure.db.models import User
from memora.infrastructure.db.session import DATA_ROOT
from memora.infrastructure.notes.filesystem import (
    NoteAlreadyExists,
    NoteConflict,
    NoteNotFound,
    NotePathInvalid,
    markdown_files,
)
from memora.infrastructure.runtime.layout import user_storage
from memora.schemas import NoteWrite

router = APIRouter(prefix="/api/workspace", tags=["notes"])


def _http_note_error(
    error: NoteNotFound | NoteAlreadyExists | NoteConflict | NotePathInvalid,
) -> NoReturn:
    if isinstance(error, NoteNotFound):
        raise HTTPException(404, "Note not found") from error
    if isinstance(error, NoteAlreadyExists):
        raise HTTPException(409, "A note already exists at this path") from error
    if isinstance(error, NoteConflict):
        raise HTTPException(
            409, "Note changed since it was opened; reload before saving"
        ) from error
    if isinstance(error, NotePathInvalid):
        raise HTTPException(422, "Note path must stay inside the Project") from error
    raise error


def _project_id(project_id: str) -> str:
    return project_id


@asynccontextmanager
async def _scope(
    user: User, project_id: str | None, action: Action
) -> AsyncIterator[tuple[Path, Path, str, str]]:
    async with project_access(user, project_id, action) as access:
        history = user_storage(DATA_ROOT, access.workspace).history_dir(
            access.project.id
        )
        yield access.root, history, access.workspace.id, access.project.id


@router.get("/projects/{project_id}/notes/{note_path:path}")
async def read_note(
    note_path: str,
    user: User = Depends(authenticated_user),
    project_id: str | None = Depends(_project_id),
) -> dict[str, str]:
    async with _scope(user, project_id, Action.READ) as (root, _, _, _):
        try:
            return asdict(await markdown_files.read(root, note_path))
        except (NoteNotFound, NotePathInvalid) as error:
            _http_note_error(error)


@router.post("/projects/{project_id}/notes")
async def create_note(
    data: NoteWrite,
    path: str,
    user: User = Depends(authenticated_user),
    project_id: str | None = Depends(_project_id),
) -> dict[str, str]:
    async with _scope(user, project_id, Action.WRITE) as (
        root,
        _,
        workspace_id,
        selected,
    ):
        try:
            result = asdict(await markdown_files.create(root, path, data.content))
        except (NoteAlreadyExists, NotePathInvalid) as error:
            _http_note_error(error)
        await projects.refresh_ownership_evidence(workspace_id, selected)
        return result


@router.put("/projects/{project_id}/notes/{note_path:path}")
async def update_note(
    note_path: str,
    data: NoteWrite,
    user: User = Depends(authenticated_user),
    project_id: str | None = Depends(_project_id),
) -> dict[str, str]:
    async with _scope(user, project_id, Action.WRITE) as (
        root,
        history,
        workspace_id,
        selected,
    ):
        try:
            result = asdict(
                await markdown_files.update(
                    root, note_path, data.content, data.expected_sha256, history=history
                )
            )
        except (NoteNotFound, NoteConflict, NotePathInvalid) as error:
            _http_note_error(error)
        await projects.refresh_ownership_evidence(workspace_id, selected)
        return result


@router.get("/projects/{project_id}/history")
async def history(
    project_id: str,
    path: str,
    revision: str | None = None,
    user: User = Depends(authenticated_user),
) -> list[dict[str, object]] | dict[str, str]:
    async with _scope(user, project_id, Action.HISTORY) as (root, folder, _, _):
        try:
            return await to_thread(
                markdown_files.revisions, root, path, folder, revision
            )
        except (NoteNotFound, NotePathInvalid) as error:
            _http_note_error(error)


@router.get("/notes/{note_path:path}")
async def read_default_note(
    note_path: str, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    return await read_note(note_path, user, None)


@router.post("/notes")
async def create_default_note(
    data: NoteWrite, path: str, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    return await create_note(data, path, user, None)


@router.put("/notes/{note_path:path}")
async def update_default_note(
    note_path: str, data: NoteWrite, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    return await update_note(note_path, data, user, None)
