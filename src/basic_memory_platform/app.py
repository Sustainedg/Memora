"""Standalone control plane; Basic Memory is managed as an external package."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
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


def token_for(user: User) -> str:
    expiry = datetime.now(UTC) + timedelta(hours=12)
    return jwt.encode({"sub": user.id, "exp": expiry}, SECRET, algorithm="HS256")


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> str:
    """Serve a minimal usable account and installation control panel."""
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Basic Memory Platform</title><style>body{font:16px system-ui;background:#f4f5f7;color:#17202a;margin:3rem auto;max-width:900px;padding:0 1rem}section{background:white;padding:1.4rem;margin:1rem 0;border-radius:12px}input,button,select{font:inherit;padding:.65rem;margin:.3rem}button{cursor:pointer}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:.6rem}.cards p{background:#f4f5f7;padding:1rem;border-radius:8px}.cards strong{font-size:1.2rem}article{border-top:1px solid #ddd;padding-top:.6rem}article pre,#status{white-space:pre-wrap;overflow-wrap:anywhere}</style>
<h1>Basic Memory</h1><section><h2>Account</h2><input id="email" type="email" placeholder="Email"><input id="password" type="password" placeholder="Password (12+ characters)"><button onclick="auth('register')">Register</button><button onclick="auth('login')">Sign in</button><p id="message"></p></section>
<section id="adminControls" style="display:none"><h2>Installation management</h2><button onclick="call('/api/installation')">Check version</button><button onclick="call('/api/installation/install','POST')">Install Basic Memory</button><button onclick="call('/api/installation/upgrade','POST')">Upgrade Basic Memory</button></section>
<section id="platformOverview" style="display:none"><h2>Platform overview</h2><button onclick="call('/api/admin/overview')">Refresh all users</button><pre id="platformStatus"></pre></section>
<section><h2>Embedding setup</h2><select id="provider"><option value="fastembed">Local FastEmbed</option><option value="openai">OpenAI compatible API</option></select><input id="model" placeholder="Model name"><input id="dimensions" type="number" placeholder="Dimensions (optional)"><input id="api_base" placeholder="API base URL"><input id="api_key" type="password" placeholder="API key"><button onclick="embedding('test')">Test connection</button><button onclick="embedding('save')">Save settings</button></section>
<section><h2>Workspace overview</h2><button onclick="call('/api/dashboard')">Refresh status</button><div class="cards"><p>Notes<br><strong id="notes">—</strong></p><p>Storage<br><strong id="storage">—</strong></p><p>Vectors ready<br><strong id="vectors">—</strong></p><p>Database<br><strong id="backend">—</strong></p></div><p id="runtime">Sign in to load your workspace.</p><div id="previews"></div><pre id="status"></pre></section>
<script>async function auth(action){let r=await fetch('/api/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:email.value,password:password.value})});let x=await r.json();if(!r.ok){message.textContent=x.detail||'Request failed';return}sessionStorage.token=x.access_token;message.textContent='Signed in';let me=await fetch('/api/me',{headers:{Authorization:'Bearer '+sessionStorage.token}});let profile=await me.json();adminControls.style.display=profile.is_admin?'block':'none';platformOverview.style.display=profile.is_admin?'block':'none';await loadSettings();await call(profile.is_admin?'/api/admin/overview':'/api/dashboard')}async function loadSettings(){let r=await fetch('/api/setup/embedding',{headers:{Authorization:'Bearer '+sessionStorage.token}});let x=await r.json();provider.value=x.provider;model.value=x.model;api_base.value=x.api_base||'';dimensions.value=x.dimensions||'';api_key.placeholder=x.key_saved?'API key saved (blank keeps existing)':'API key (optional)'}function settings(){return {provider:provider.value,model:model.value,dimensions:dimensions.value?Number(dimensions.value):null,api_base:api_base.value||null,api_key:api_key.value||null}}async function embedding(action){let test=action==='test';let r=await fetch(test?'/api/setup/embedding/test':'/api/setup/embedding',{method:test?'POST':'PUT',headers:{'Content-Type':'application/json',Authorization:'Bearer '+sessionStorage.token},body:JSON.stringify(settings())});let x=await r.json();message.textContent=JSON.stringify(x);if(!test&&r.ok)await loadSettings()}async function call(path,method='GET'){let r=await fetch(path,{method,headers:{Authorization:'Bearer '+sessionStorage.token}});let x=await r.json();if(!r.ok){status.textContent=x.detail||JSON.stringify(x);return}if(path==='/api/dashboard'){notes.textContent=x.notes;storage.textContent=(x.storage_bytes/1048576).toFixed(2)+' MB';vectors.textContent=x.vectors.ready+' / '+x.vectors.total+' ('+x.vectors.pending+' pending)';backend.textContent=x.database_backend||'sqlite';runtime.textContent=x.runtime.running?'Basic Memory API running':'API: '+(x.runtime.reason||'stopped');previews.replaceChildren();for(const item of x.previews){let article=document.createElement('article');let heading=document.createElement('h3');heading.textContent=item.path;let body=document.createElement('pre');body.textContent=item.preview;article.append(heading,body);previews.append(article)}}else if(path==='/api/admin/overview'){platformStatus.textContent=JSON.stringify(x,null,2)}else{status.textContent=JSON.stringify(x,null,2)}}</script></html>"""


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
