import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from memora.infrastructure.project_storage import (
    ProjectDirectoryMissing,
    StoragePathViolation,
    _ensure_directory,
)


def _path(snapshot: Path, root: Path, *, create: bool) -> Path:
    """Validate the parent chain, then the snapshot itself, before any access."""
    try:
        _ensure_directory(snapshot.parent, root, create=create)
    except ProjectDirectoryMissing:
        raise
    except StoragePathViolation as error:
        raise OSError("Invalid snapshot path") from error
    if snapshot.is_symlink():
        raise OSError("Invalid snapshot path")
    return snapshot


class IndexJob(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    operation: Literal["index", "restart"] = "index"
    full: bool
    error: str | None = None
    recovery_failed: bool = False
    settings_applied: bool = False
    status: Literal["running", "failed", "interrupted", "succeeded"] = "running"
    stage: Literal["check", "configure", "registry", "index", "verify", "restart"] = (
        "check"
    )
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    completed: int = 0
    total: int = 0


def _save(snapshot: Path, job: IndexJob, root: Path) -> None:
    path = _path(snapshot, root, create=True)
    temp = snapshot.parent / f".vector-{uuid4().hex}.tmp"
    try:
        with temp.open("x", encoding="utf8") as stream:
            stream.write(job.model_dump_json())
        if os.name != "nt":
            temp.chmod(0o600)
        # A concurrent Windows reader can hold the old snapshot open briefly.
        for attempt in range(5):
            try:
                temp.replace(path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)
    finally:
        temp.unlink(missing_ok=True)


def _last(snapshot: Path, root: Path, active: bool = False) -> IndexJob | None:
    try:
        path = _path(snapshot, root, create=False)
    except ProjectDirectoryMissing:
        return None
    if not path.exists():
        return None
    # A concurrent Windows writer can replace the snapshot while it is read;
    # the writer side already retries, so the reader mirrors that tolerance.
    for attempt in range(5):
        try:
            payload = path.read_bytes()
            break
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)
    job = IndexJob.model_validate_json(payload)
    if not active and job.status == "running":
        job.status = "interrupted"
        job.finished_at = datetime.now(UTC)
        _save(snapshot, job, root)
    return job
