"""Standalone control plane; Basic Memory is managed as an external package."""

import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    String,
    Uuid,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DATA_ROOT = Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve()
DATABASE_URL = os.getenv(
    "BMP_DATABASE_URL", f"sqlite+aiosqlite:///{(DATA_ROOT / 'platform.db').as_posix()}"
)
SECRET = os.getenv("BMP_SECRET_KEY")
if not SECRET:
    raise RuntimeError(
        "Set BMP_SECRET_KEY to a random secret before starting the platform"
    )

engine = create_async_engine(DATABASE_URL)
sessions = async_sessionmaker(engine, expire_on_commit=False)
passwords = PasswordHash.recommended()
bearer = HTTPBearer()
registration_lock = asyncio.Lock()


class Base(DeclarativeBase):
    """Platform-owned metadata, independent from Basic Memory's database."""


class User(Base):
    __tablename__ = "user_account"
    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    workspace: Mapped["Workspace"] = relationship(back_populates="owner", uselist=False)


class Workspace(Base):
    __tablename__ = "workspace"
    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("user_account.id"), unique=True)
    data_dir: Mapped[str] = mapped_column(String(2048), unique=True)
    owner: Mapped[User] = relationship(back_populates="workspace")


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        columns = await connection.run_sync(
            lambda sync_connection: {
                column["name"]
                for column in inspect(sync_connection).get_columns("user_account")
            }
        )
        if "is_admin" not in columns:
            await connection.execute(
                text(
                    "ALTER TABLE user_account ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT false"
                )
            )
        if (
            await connection.scalar(
                select(func.count()).select_from(User).where(User.is_admin)
            )
            == 0
        ):
            earliest_user = (
                select(User.id)
                .order_by(User.created_at, User.id)
                .limit(1)
                .scalar_subquery()
            )
            await connection.execute(
                User.__table__.update()
                .where(User.id == earliest_user)
                .values(is_admin=True)
            )
    parsed_database_url = make_url(DATABASE_URL)
    database_path = parsed_database_url.database
    if (
        os.name != "nt"
        and parsed_database_url.drivername.startswith("sqlite")
        and database_path
        and database_path != ":memory:"
    ):
        Path(database_path).chmod(0o600)
    yield
    from basic_memory_platform.manager import stop_workspace_apis

    await stop_workspace_apis()
    await engine.dispose()


app = FastAPI(title="Basic Memory Control Plane", lifespan=lifespan)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class EmbeddingSettings(BaseModel):
    provider: str = Field(pattern="^(fastembed|openai)$")
    model: str = Field(min_length=1, max_length=200)
    api_base: str | None = Field(default=None, max_length=1000)
    api_key: str | None = Field(default=None, max_length=2000)
    dimensions: int | None = Field(default=None, gt=0, le=65536)
    clear_api_key: bool = False


class NoteWrite(BaseModel):
    content: str = Field(max_length=2_000_000)
    expected_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


WORKSPACE_SETTING_DEFAULTS: dict[str, object] = {
    "env": "dev", "log_level": "INFO", "semantic_vector_index": "pgvector",
    "semantic_embedding_batch_size": 64, "semantic_embedding_request_concurrency": 4,
    "semantic_embedding_timeout": 30.0, "semantic_embedding_sync_batch_size": 100,
    "semantic_vector_k": 10, "semantic_min_similarity": 0.5,
    "default_search_type": "hybrid", "reranker_enabled": False,
    "reranker_provider": "fastembed", "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
    "reranker_candidates": 20, "index_changes": True, "index_batch_size": 50,
    "index_parse_max_concurrent": 4, "index_entity_max_concurrent": 4,
    "index_delay": 1, "watch_project_reload_interval": 5,
    "date_order": "YMD", "kebab_filenames": False,
    "write_note_overwrite_default": False, "read_only": False,
    "enable_posix_tools": False, "enable_project_delete": False,
    "ensure_frontmatter_on_sync": True, "permalinks_include_project": False,
    "cli_output_style": "rich", "auto_update": False, "update_check_interval": 86400,
}
WORKSPACE_SETTING_BOUNDS: dict[str, tuple[float, float]] = {
    "semantic_embedding_batch_size": (1, 4096), "semantic_embedding_request_concurrency": (1, 128),
    "semantic_embedding_timeout": (1, 600), "semantic_embedding_sync_batch_size": (1, 10000),
    "semantic_vector_k": (1, 1000), "semantic_min_similarity": (0, 1),
    "reranker_candidates": (1, 1000), "index_batch_size": (1, 10000),
    "index_parse_max_concurrent": (1, 128), "index_entity_max_concurrent": (1, 128),
    "index_delay": (0, 3600), "watch_project_reload_interval": (1, 3600),
    "update_check_interval": (60, 31536000),
}
WORKSPACE_SETTING_CHOICES: dict[str, set[str]] = {
    "env": {"dev", "user", "test"}, "log_level": {"TRACE", "DEBUG", "INFO", "WARNING", "ERROR"},
    "semantic_vector_index": {"pgvector", "milvus"}, "default_search_type": {"text", "vector", "hybrid"},
    "reranker_provider": {"fastembed", "openai", "litellm"}, "date_order": {"YMD", "DMY", "MDY"},
    "cli_output_style": {"rich", "plain"},
}
WORKSPACE_SETTING_TEXT = {"reranker_model"}
WORKSPACE_SETTING_BOOLEANS = {key for key, value in WORKSPACE_SETTING_DEFAULTS.items() if isinstance(value, bool)}


def token_for(user: User) -> str:
    expiry = datetime.now(UTC) + timedelta(hours=12)
    return jwt.encode({"sub": user.id, "exp": expiry}, SECRET, algorithm="HS256")


_PACKAGED_FRONTEND = Path(__file__).resolve().parent / "frontend"
_DEVELOPMENT_FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
FRONTEND_DIST = (
    _PACKAGED_FRONTEND
    if (_PACKAGED_FRONTEND / "index.html").is_file()
    else _DEVELOPMENT_FRONTEND
)


@app.get("/", include_in_schema=False)
async def frontend_index() -> Response:
    """Serve the separately built frontend when it is available."""
    index = FRONTEND_DIST / "index.html"
    if index.is_file():
        return FileResponse(index)
    return Response(
        "Frontend is not built. Run `npm --prefix frontend run build`.",
        status_code=503,
        media_type="text/plain",
    )


@app.get("/assets/{asset_path:path}", include_in_schema=False)
async def frontend_asset(asset_path: str) -> Response:
    asset = (FRONTEND_DIST / "assets" / asset_path).resolve()
    assets_root = (FRONTEND_DIST / "assets").resolve()
    if not asset.is_relative_to(assets_root) or not asset.is_file():
        raise HTTPException(404, "Asset not found")
    return FileResponse(asset)


@app.post("/api/register")
async def register(data: Credentials) -> dict[str, str]:
    """Create an account and a private data root."""
    async with registration_lock, sessions() as session:
        email = str(data.email).lower()
        if await session.scalar(select(User.id).where(User.email == email)):
            raise HTTPException(409, "Email already registered")
        first_account = (
            await session.scalar(select(func.count()).select_from(User)) == 0
        )
        user = User(
            email=email,
            password_hash=passwords.hash(data.password),
            is_admin=first_account,
        )
        session.add(user)
        await session.flush()
        home = DATA_ROOT / "users" / user.id
        (home / "config").mkdir(parents=True, exist_ok=True)
        (home / "notes").mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            home.chmod(0o700)
            (home / "config").chmod(0o700)
            (home / "notes").chmod(0o700)
        from basic_memory_platform.manager import provision_workspace_database

        database_settings = await provision_workspace_database(user.id)
        database_settings.pop("database_name", None)
        config_file = home / "config" / "config.json"
        config_file.write_text(
            json.dumps(database_settings, indent=2), encoding="utf-8"
        )
        if os.name != "nt":
            config_file.chmod(0o600)
        session.add(Workspace(owner_id=user.id, data_dir=str(home)))
        await session.commit()
        return {"access_token": token_for(user), "token_type": "bearer"}


@app.post("/api/login")
async def login(data: Credentials) -> dict[str, str]:
    """Authenticate an existing platform account."""
    async with sessions() as session:
        user = await session.scalar(
            select(User).where(User.email == str(data.email).lower())
        )
        if user is None or not passwords.verify(data.password, user.password_hash):
            raise HTTPException(401, "Invalid email or password")
        return {"access_token": token_for(user), "token_type": "bearer"}


async def authenticated_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
) -> User:
    """Resolve a signed-in platform account from its bearer token."""
    try:
        claims = jwt.decode(credentials.credentials, SECRET, algorithms=["HS256"])
        user_id = str(claims["sub"])
    except (jwt.PyJWTError, KeyError, TypeError) as error:
        raise HTTPException(401, "Invalid access token") from error
    async with sessions() as session:
        user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(401, "Account no longer exists")
    return user


async def administrator(user: User = Depends(authenticated_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Administrator access required")
    return user


async def user_workspace(user: User) -> Workspace:
    async with sessions() as session:
        workspace = await session.scalar(
            select(Workspace).where(Workspace.owner_id == user.id)
        )
    if workspace is None:
        raise HTTPException(404, "Workspace not found")
    return workspace


async def run_provider_check(workspace: Workspace, settings: EmbeddingSettings) -> None:
    """Verify the actual embedder from the separately installed Basic Memory runtime."""
    from basic_memory_platform.manager import runtime_python, workspace_environment

    python = runtime_python(DATA_ROOT)
    if not python.exists():
        raise HTTPException(
            409, "Install Basic Memory before testing an embedding provider"
        )
    environment = workspace_environment(Path(workspace.data_dir))
    request = settings.model_dump() | {"action": "test"}
    process = await asyncio.create_subprocess_exec(
        str(python),
        str(Path(__file__).with_name("worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=environment,
    )
    stdout, _ = await process.communicate(json.dumps(request).encode())
    if process.returncode:
        raise HTTPException(
            502, "Embedding connection failed; verify provider settings"
        )
    if not stdout:
        raise HTTPException(502, "Embedding worker returned no result")


@app.get("/api/installation")
async def installation(_: User = Depends(authenticated_user)) -> dict[str, object]:
    """Report the managed Basic Memory virtual environment without importing it."""
    from basic_memory_platform.manager import installation_status

    try:
        return await installation_status(DATA_ROOT)
    except httpx.HTTPError as error:
        raise HTTPException(
            502, "Could not reach PyPI to check Basic Memory updates"
        ) from error


@app.get("/api/me")
async def me(user: User = Depends(authenticated_user)) -> dict[str, object]:
    return {"id": user.id, "email": user.email, "is_admin": user.is_admin}


@app.get("/api/admin/overview")
async def platform_overview(
    _: User = Depends(administrator),
) -> dict[str, object]:
    """Aggregate workspace health without exposing other users' note contents."""
    from basic_memory_platform.manager import installation_status
    from basic_memory_platform.workspace import workspace_summary

    async with sessions() as session:
        user_count = await session.scalar(select(func.count()).select_from(User))
        workspaces = (await session.scalars(select(Workspace))).all()
    summaries = await asyncio.gather(
        *(workspace_summary(Path(workspace.data_dir)) for workspace in workspaces)
    )
    try:
        installation = await installation_status(DATA_ROOT)
    except httpx.HTTPError:
        installation = {"installed": False, "error": "Could not reach PyPI"}
    return {
        "users": user_count,
        "workspaces": len(workspaces),
        "notes": sum(int(summary["notes"]) for summary in summaries),
        "storage_bytes": sum(int(summary["storage_bytes"]) for summary in summaries),
        "vectors": {
            key: sum(int(summary["vectors"][key]) for summary in summaries)
            for key in ("total", "ready", "pending")
        },
        "basic_memory": installation,
    }


@app.post("/api/installation/install")
async def install(_: User = Depends(administrator)) -> dict[str, str]:
    """Install upstream Basic Memory into the platform-managed environment."""
    from basic_memory_platform.manager import install_or_upgrade

    try:
        return await install_or_upgrade(DATA_ROOT, upgrade=False)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error


@app.post("/api/installation/upgrade")
async def upgrade(_: User = Depends(administrator)) -> dict[str, str]:
    """Upgrade the shared upstream Basic Memory runtime."""
    from basic_memory_platform.manager import install_or_upgrade

    try:
        return await install_or_upgrade(DATA_ROOT, upgrade=True)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error


@app.post("/api/setup/embedding/test")
async def test_embedding(
    settings: EmbeddingSettings,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    config_path = Path(workspace.data_dir) / "config" / "config.json"
    if config_path.exists() and not settings.api_key and not settings.clear_api_key:
        saved = json.loads(config_path.read_text("utf-8")).get(
            "semantic_embedding_api_key"
        )
        if saved:
            settings = settings.model_copy(update={"api_key": saved})
    await run_provider_check(workspace, settings)
    return {"status": "connected"}


@app.put("/api/setup/embedding")
async def save_embedding(
    settings: EmbeddingSettings,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    """Save provider fields in Basic Memory's normal per-user config file."""
    workspace = await user_workspace(user)
    config_dir = Path(workspace.data_dir) / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.json"
    existing = (
        json.loads(config_path.read_text("utf-8")) if config_path.exists() else {}
    )
    existing.update(
        semantic_embedding_provider=settings.provider,
        semantic_embedding_model=settings.model,
        semantic_embedding_api_base=settings.api_base,
        semantic_embedding_dimensions=settings.dimensions,
    )
    if settings.clear_api_key:
        existing.pop("semantic_embedding_api_key", None)
    elif settings.api_key:
        existing["semantic_embedding_api_key"] = settings.api_key
    temporary = config_path.with_suffix(".json.tmp")
    if os.name != "nt" and temporary.exists():
        temporary.chmod(0o600)
    temporary.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    temporary.replace(config_path)
    if os.name != "nt":
        config_path.chmod(0o600)
    return {"status": "saved"}


@app.get("/api/setup/embedding")
async def embedding_settings(
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    """Return this user's non-secret provider settings and whether a key is saved."""
    workspace = await user_workspace(user)
    config_path = Path(workspace.data_dir) / "config" / "config.json"
    if not config_path.exists():
        return {
            "configured": False,
            "provider": "fastembed",
            "model": "BAAI/bge-small-en-v1.5",
            "key_saved": False,
        }
    config = json.loads(config_path.read_text("utf-8"))
    return {
        "configured": "semantic_embedding_model" in config,
        "provider": config.get("semantic_embedding_provider", "fastembed"),
        "model": config.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5"),
        "api_base": config.get("semantic_embedding_api_base"),
        "dimensions": config.get("semantic_embedding_dimensions"),
        "key_saved": bool(config.get("semantic_embedding_api_key")),
    }


@app.get("/api/setup/config")
async def workspace_settings(user: User = Depends(authenticated_user)) -> dict[str, object]:
    """Return editable Basic Memory runtime settings, never returning credentials."""
    workspace = await user_workspace(user)
    config_path = Path(workspace.data_dir) / "config" / "config.json"
    config = json.loads(config_path.read_text("utf-8")) if config_path.exists() else {}
    values = {key: config.get(key, default) for key, default in WORKSPACE_SETTING_DEFAULTS.items()}
    values["database_backend"] = config.get("database_backend", "sqlite")
    values["database_url_configured"] = bool(config.get("database_url"))
    values["semantic_embedding_api_key_configured"] = bool(config.get("semantic_embedding_api_key"))
    values["reranker_api_key_configured"] = bool(config.get("reranker_api_key"))
    return {
        **values,
        "editable_settings": {
            key: values[key] for key in WORKSPACE_SETTING_DEFAULTS
        },
    }


@app.put("/api/setup/config")
async def save_workspace_settings(
    values: dict[str, object], user: User = Depends(authenticated_user)
) -> dict[str, str]:
    """Validate and persist only explicitly supported non-secret settings."""
    unknown = set(values) - WORKSPACE_SETTING_DEFAULTS.keys()
    if unknown:
        raise HTTPException(422, f"Unsupported settings: {', '.join(sorted(unknown))}")
    clean: dict[str, object] = {}
    for key, value in values.items():
        if key in WORKSPACE_SETTING_BOOLEANS:
            if not isinstance(value, bool):
                raise HTTPException(422, f"{key} must be a boolean")
        elif key in WORKSPACE_SETTING_CHOICES:
            if not isinstance(value, str) or value not in WORKSPACE_SETTING_CHOICES[key]:
                raise HTTPException(422, f"Invalid value for {key}")
        elif key in WORKSPACE_SETTING_TEXT:
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise HTTPException(422, f"{key} must be a non-empty string under 200 characters")
        else:
            low, high = WORKSPACE_SETTING_BOUNDS[key]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high:
                raise HTTPException(422, f"{key} must be between {low} and {high}")
        clean[key] = value
    workspace = await user_workspace(user)
    config_dir = Path(workspace.data_dir) / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.json"
    existing = json.loads(config_path.read_text("utf-8")) if config_path.exists() else {}
    existing.update(clean)
    temporary = config_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    temporary.replace(config_path)
    if os.name != "nt":
        config_path.chmod(0o600)
    return {"status": "saved"}


@app.get("/api/dashboard")
async def dashboard_status(
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    """Start this account's isolated Basic Memory API and return its status summary."""
    from basic_memory_platform.manager import ensure_api_server
    from basic_memory_platform.workspace import workspace_summary

    workspace = await user_workspace(user)
    runtime = await ensure_api_server(Path(workspace.data_dir), DATA_ROOT)
    summary = await workspace_summary(Path(workspace.data_dir))
    return {**summary, "runtime": runtime, "api_base": "/api/memory"}


@app.get("/api/workspace/graph")
async def graph_data(user: User = Depends(authenticated_user)) -> dict[str, object]:
    """Return the signed-in user's Markdown wikilink graph."""
    from basic_memory_platform.workspace import workspace_graph

    workspace = await user_workspace(user)
    return await workspace_graph(Path(workspace.data_dir))


@app.get("/api/workspace/notes/{note_path:path}")
async def read_note(note_path: str, user: User = Depends(authenticated_user)) -> dict[str, str]:
    """Read one Markdown note after enforcing workspace path containment."""
    workspace = await user_workspace(user)
    root = (Path(workspace.data_dir) / "notes").resolve()
    candidate = root / note_path
    note = candidate.resolve()
    if (
        candidate.is_symlink()
        or not note.is_relative_to(root)
        or note.suffix.lower() != ".md"
        or not note.is_file()
    ):
        raise HTTPException(404, "Note not found")
    return {"path": note.relative_to(root).as_posix(), "content": note.read_text("utf-8", errors="replace")}


def _workspace_note_path(workspace: Workspace, note_path: str) -> tuple[Path, Path]:
    root = (Path(workspace.data_dir) / "notes").resolve()
    relative = Path(note_path)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts):
        raise HTTPException(422, "Note path must stay inside the workspace")
    if relative.suffix.lower() != ".md" or not relative.name.strip():
        raise HTTPException(422, "Note path must end in .md")
    candidate = root / relative
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(422, "Note path must stay inside the workspace")
    parent = candidate.parent
    while parent != root:
        if parent.is_symlink():
            raise HTTPException(422, "Note path cannot use a symbolic link")
        parent = parent.parent
    if candidate.is_symlink():
        raise HTTPException(422, "Note path cannot use a symbolic link")
    return root, candidate


@app.post("/api/workspace/notes")
async def create_note(
    data: NoteWrite,
    path: str,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    """Create a Markdown note in the current user's workspace."""
    workspace = await user_workspace(user)
    _, target = _workspace_note_path(workspace, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="") as note_file:
            note_file.write(data.content)
    except FileExistsError as error:
        raise HTTPException(409, "A note already exists at this path") from error
    return {"path": path, "sha256": hashlib.sha256(data.content.encode()).hexdigest()}


@app.put("/api/workspace/notes/{note_path:path}")
async def update_note(
    note_path: str,
    data: NoteWrite,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    """Update an existing Markdown note with an optimistic concurrency check."""
    workspace = await user_workspace(user)
    _, target = _workspace_note_path(workspace, note_path)
    if not target.is_file():
        raise HTTPException(404, "Note not found")
    current = target.read_text("utf-8", errors="replace")
    current_hash = hashlib.sha256(current.encode()).hexdigest()
    if data.expected_sha256 and data.expected_sha256 != current_hash:
        raise HTTPException(409, "Note changed since it was opened; reload before saving")
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    temporary.write_text(data.content, encoding="utf-8", newline="")
    temporary.replace(target)
    digest = hashlib.sha256(data.content.encode()).hexdigest()
    return {"path": note_path, "sha256": digest}


@app.api_route(
    "/api/memory/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
)
async def memory_api_proxy(
    path: str,
    request: Request,
    user: User = Depends(authenticated_user),
) -> Response:
    """Proxy Basic Memory's API through the account's authenticated workspace."""
    import httpx

    from basic_memory_platform.manager import ensure_api_server

    workspace = await user_workspace(user)
    runtime = await ensure_api_server(Path(workspace.data_dir), DATA_ROOT)
    if not runtime["running"]:
        raise HTTPException(503, str(runtime["reason"]))
    async with httpx.AsyncClient(timeout=60) as client:
        upstream = await client.request(
            request.method,
            f"{runtime['url']}/{path}",
            params=request.query_params,
            content=await request.body(),
            headers={
                key: value
                for key, value in request.headers.items()
                if key.lower() not in {"host", "authorization", "content-length"}
            },
        )
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )
