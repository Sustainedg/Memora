"""Human note routes; authorization is resolved before entering the file adapter."""

from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException

from basic_memory_platform.api.dependencies import active_project, project_root
from basic_memory_platform.auth import authenticated_user, user_workspace
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.notes.filesystem import (
    NoteAlreadyExists,
    NoteConflict,
    NoteNotFound,
    NotePathInvalid,
    markdown_files,
)
from basic_memory_platform.schemas import NoteWrite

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


@router.get("/notes/{note_path:path}")
async def read_default_note(
    note_path: str, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, None)
        root = await project_root(workspace, project)
        note = await markdown_files.read(root, note_path)
        return {"path": note.path, "content": note.content}
    except (NoteNotFound, NotePathInvalid) as error:
        _http_note_error(error)


@router.get("/projects/{project_id}/notes/{note_path:path}")
async def read_project_note(
    project_id: str,
    note_path: str,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, project_id)
        root = await project_root(workspace, project)
        note = await markdown_files.read(root, note_path)
        return {"path": note.path, "content": note.content}
    except (NoteNotFound, NotePathInvalid) as error:
        _http_note_error(error)


@router.post("/notes")
async def create_default_note(
    data: NoteWrite,
    path: str,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, None)
        result = await markdown_files.create(
            await project_root(workspace, project), path, data.content
        )
        return {"path": result.path, "sha256": result.sha256}
    except (NoteAlreadyExists, NotePathInvalid) as error:
        _http_note_error(error)


@router.post("/projects/{project_id}/notes")
async def create_project_note(
    project_id: str,
    data: NoteWrite,
    path: str,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, project_id)
        result = await markdown_files.create(
            await project_root(workspace, project), path, data.content
        )
        return {"path": result.path, "sha256": result.sha256}
    except (NoteAlreadyExists, NotePathInvalid) as error:
        _http_note_error(error)


@router.put("/notes/{note_path:path}")
async def update_default_note(
    note_path: str,
    data: NoteWrite,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, None)
        result = await markdown_files.update(
            await project_root(workspace, project),
            note_path,
            data.content,
            data.expected_sha256,
        )
        return {"path": result.path, "sha256": result.sha256}
    except (NoteNotFound, NoteConflict, NotePathInvalid) as error:
        _http_note_error(error)


@router.put("/projects/{project_id}/notes/{note_path:path}")
async def update_project_note(
    project_id: str,
    note_path: str,
    data: NoteWrite,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    try:
        project = await active_project(workspace, project_id)
        result = await markdown_files.update(
            await project_root(workspace, project),
            note_path,
            data.content,
            data.expected_sha256,
        )
        return {"path": result.path, "sha256": result.sha256}
    except (NoteNotFound, NoteConflict, NotePathInvalid) as error:
        _http_note_error(error)
