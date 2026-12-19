import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def _path(home: Path) -> Path:
    path = home / "vector-job.json"
    if path.is_symlink() or path.resolve().parent != home.resolve():
        raise OSError("Invalid snapshot path")
    return path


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


def _save(home: Path, job: IndexJob) -> None:
    path = _path(home)
    temp = home / f".vector-{uuid4().hex}.tmp"
    try:
        with temp.open("x", encoding="utf8") as stream:
            stream.write(job.model_dump_json())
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


def _last(home: Path, active: bool = False) -> IndexJob | None:
    path = _path(home)
    if not path.exists():
        return None
    job = IndexJob.model_validate_json(path.read_bytes())
    if not active and job.status == "running":
        job.status = "interrupted"
        job.finished_at = datetime.now(UTC)
        _save(home, job)
    return job
