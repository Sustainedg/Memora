"""Private installation files and compatibility with explicitly configured instances."""

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field

from memora.infrastructure import environment


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=48)
    database_url: str | None
    admin_id: str


class PendingInstallation(BaseModel):
    """The private record written before an installation changes anything."""

    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=48)
    database_url: str | None
    admin_id: str
    engine: dict[str, object] = Field(default_factory=dict)


def private_write(path: Path, value: str) -> None:
    with NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            file.write(value)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            temporary.replace(path)
        finally:
            file.close()
            temporary.unlink(missing_ok=True)


def read_deployment(path: Path) -> Deployment:
    try:
        return Deployment.model_validate_json(path.read_bytes())
    except ValueError:
        raise RuntimeError("Invalid installation file. Restore your backup.") from None


def read_pending(path: Path) -> PendingInstallation:
    try:
        return PendingInstallation.model_validate_json(path.read_bytes())
    except ValueError:
        raise RuntimeError("Invalid installation file. Restore your backup.") from None


@dataclass(frozen=True)
class RuntimeConfig:
    root: Path
    database_url: str = field(repr=False)
    secret: str = field(repr=False)
    shared: bool


#: The data directory the container used before the rename.
LEGACY_DATA_DIRECTORY = Path("/var/lib/basic-memory-platform")


def _has_installation(root: Path) -> bool:
    """Whether a directory already holds an installation."""
    return (root / "deployment.json").exists() or (root / "platform.db").exists()


def data_root() -> Path:
    """The directory that holds the installation data.

    Memora renamed the container data directory. An installation that still
    mounts the old directory keeps its data there, so the platform falls back
    to it while the new directory is still empty. Without the fallback a
    container that was recreated with a new compose file would start with an
    empty directory and ask for a new installation.
    """
    root = Path(environment.get("DATA_DIR") or "./platform-data").resolve()
    legacy = LEGACY_DATA_DIRECTORY
    if legacy.is_dir() and _has_installation(legacy) and not _has_installation(root):
        return legacy
    return root


def load_config(root: Path) -> RuntimeConfig | None:
    path = root / "deployment.json"
    database = environment.get("DATABASE_URL")
    secret = environment.get("SECRET_KEY")
    mode = environment.get("ENGINE_MODE")
    if path.exists():
        if secret or database or mode:
            raise RuntimeError(
                "Do not mix wizard credentials with deployment overrides"
            )
        saved = read_deployment(path)
        database, secret, mode = saved.database_url, saved.secret, "shared"
    if not secret:
        if database or mode:
            raise RuntimeError("Existing deployment requires MEMORA_SECRET_KEY")
        return None
    if mode and mode not in {"shared", "isolated"}:
        raise ValueError("Invalid MEMORA_ENGINE_MODE")
    return RuntimeConfig(
        root,
        database or f"sqlite+aiosqlite:///{(root / 'platform.db').as_posix()}",
        secret,
        mode == "shared",
    )


def configure(root: Path) -> RuntimeConfig | None:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = load_config(root)
    if config:
        return config
    code = root / "setup.code"
    if not code.exists():
        if any(item.name != "lost+found" for item in root.iterdir()):
            raise RuntimeError(
                "Data directory is not empty. Restore the deployment configuration."
            )
        private_write(code, secrets.token_urlsafe(18))
    return None


def job_state(root: Path) -> dict[str, str]:
    path = root / "setup-state.json"
    if not path.exists():
        return {"status": "new"}
    state = json.loads(path.read_text("utf8"))
    return {"status": state["status"], "id": state["id"]}


def save_state(root: Path, job: str, status: str) -> None:
    private_write(root / "setup-state.json", json.dumps({"id": job, "status": status}))
