"""Standalone control plane; Basic Memory is managed as an external package."""

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from sqlalchemy import DateTime, ForeignKey, String, Uuid, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
import jwt
from uuid import uuid4

DATA_ROOT = Path(os.getenv("BMP_DATA_DIR", "./platform-data")).resolve()
DATABASE_URL = os.getenv("BMP_DATABASE_URL", f"sqlite+aiosqlite:///{DATA_ROOT / 'platform.db'}")
SECRET = os.getenv("BMP_SECRET_KEY")
if not SECRET:
    raise RuntimeError("Set BMP_SECRET_KEY to a random secret before starting the platform")

engine = create_async_engine(DATABASE_URL)
sessions = async_sessionmaker(engine, expire_on_commit=False)
passwords = PasswordHash.recommended()
bearer = HTTPBearer()


class Base(DeclarativeBase):
    """Platform-owned metadata, independent from Basic Memory's database."""


class User(Base):
    __tablename__ = "user_account"
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4()))
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), server_default=func.now())
    workspace: Mapped["Workspace"] = relationship(back_populates="owner", uselist=False)


class Workspace(Base):
    __tablename__ = "workspace"
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4()))
    owner_id: Mapped[str] = mapped_column(ForeignKey("user_account.id"), unique=True)
    data_dir: Mapped[str] = mapped_column(String(2048), unique=True)
    owner: Mapped[User] = relationship(back_populates="workspace")


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Basic Memory Control Plane", lifespan=lifespan)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


def token_for(user: User) -> str:
    return jwt.encode({"sub": user.id}, SECRET, algorithm="HS256")


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> str:
    """Serve a minimal usable account and installation control panel."""
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Basic Memory Platform</title><style>body{font:16px system-ui;background:#f4f5f7;color:#17202a;margin:3rem auto;max-width:760px;padding:0 1rem}section{background:white;padding:1.4rem;margin:1rem 0;border-radius:12px}input,button{font:inherit;padding:.65rem;margin:.3rem}button{cursor:pointer}#status{white-space:pre-wrap}</style>
<h1>Basic Memory</h1><section><h2>Account</h2><input id="email" type="email" placeholder="Email"><input id="password" type="password" placeholder="Password (12+ characters)"><button onclick="auth('register')">Register</button><button onclick="auth('login')">Sign in</button><p id="message"></p></section>
<section><h2>Installation</h2><button onclick="call('/api/installation')">Check version</button><button onclick="call('/api/installation/install','POST')">Install Basic Memory</button><button onclick="call('/api/installation/upgrade','POST')">Upgrade Basic Memory</button><pre id="status">Sign in to manage Basic Memory.</pre></section>
<script>async function auth(action){let r=await fetch('/api/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:email.value,password:password.value})});let x=await r.json();if(!r.ok){message.textContent=x.detail||'Request failed';return}sessionStorage.token=x.access_token;message.textContent='Signed in';await call('/api/installation')}async function call(path,method='GET'){let r=await fetch(path,{method,headers:{Authorization:'Bearer '+sessionStorage.token}});let x=await r.json();status.textContent=JSON.stringify(x,null,2)}</script></html>"""


@app.post("/api/register")
async def register(data: Credentials) -> dict[str, str]:
    """Create an account and a private data root."""
    async with sessions() as session:
        email = str(data.email).lower()
        if await session.scalar(select(User.id).where(User.email == email)):
            raise HTTPException(409, "Email already registered")
        user = User(email=email, password_hash=passwords.hash(data.password))
        session.add(user)
        await session.flush()
        home = DATA_ROOT / "users" / user.id
        (home / "config").mkdir(parents=True, exist_ok=True)
        (home / "notes").mkdir(parents=True, exist_ok=True)
        session.add(Workspace(owner_id=user.id, data_dir=str(home)))
        await session.commit()
        return {"access_token": token_for(user), "token_type": "bearer"}


@app.post("/api/login")
async def login(data: Credentials) -> dict[str, str]:
    """Authenticate an existing platform account."""
    async with sessions() as session:
        user = await session.scalar(select(User).where(User.email == str(data.email).lower()))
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


@app.get("/api/installation")
async def installation(_: User = Depends(authenticated_user)) -> dict[str, object]:
    """Report the managed Basic Memory virtual environment without importing it."""
    from basic_memory_platform.manager import installation_status

    return await installation_status(DATA_ROOT)


@app.post("/api/installation/install")
async def install(_: User = Depends(authenticated_user)) -> dict[str, str]:
    """Install upstream Basic Memory into the platform-managed environment."""
    from basic_memory_platform.manager import install_or_upgrade

    return await install_or_upgrade(DATA_ROOT, upgrade=False)


@app.post("/api/installation/upgrade")
async def upgrade(_: User = Depends(authenticated_user)) -> dict[str, str]:
    """Upgrade the shared upstream Basic Memory runtime."""
    from basic_memory_platform.manager import install_or_upgrade

    return await install_or_upgrade(DATA_ROOT, upgrade=True)
