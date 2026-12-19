"""One-shot installation for a new shared platform."""

import asyncio
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4

import asyncpg
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr
from sqlalchemy import URL, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from basic_memory_platform.application.provisioning import create_workspace
from basic_memory_platform.infrastructure.config import WorkspaceConfigStore
from basic_memory_platform.infrastructure.db.initialization import (
    OccupiedDatabase,
    initial_engine,
    recover_publication,
    shared_database,
)
from basic_memory_platform.infrastructure.db.migrations import upgrade
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.deployment import (
    Deployment,
    job_state,
    private_write,
    save_state,
)


class Postgres(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    host: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9_.-]+$")
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=63, pattern=r"^[a-zA-Z0-9_-]+$")
    username: str = Field(min_length=1, max_length=63, pattern=r"^[a-zA-Z0-9_-]+$")
    password: SecretStr = Field(min_length=1, max_length=1024)

    def url(self) -> str:
        return URL.create(
            "postgresql+asyncpg",
            username=self.username,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.database,
        ).render_as_string(hide_password=False)


class InitialSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    email: EmailStr = Field(max_length=320)
    password: SecretStr = Field(min_length=9, max_length=256)
    postgres: Postgres | None = None
    model: Literal["zh", "en", "openai"]
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=2000)
    rerank: bool

    def engine_values(self) -> dict[str, object]:
        model, dimensions = {
            "zh": ("BAAI/bge-small-zh-v1.5", 512),
            "en": ("BAAI/bge-small-en-v1.5", 384),
            "openai": ("text-embedding-3-small", 1536),
        }[self.model]
        values: dict[str, object] = {
            "semantic_embedding_provider": "openai"
            if self.model == "openai"
            else "fastembed",
            "semantic_embedding_model": model,
            "semantic_embedding_dimensions": dimensions,
            "reranker_enabled": self.rerank,
            "reranker_provider": "fastembed",
            "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
        }
        if self.model == "openai" and self.api_key:
            values["semantic_embedding_api_key"] = self.api_key.get_secret_value()
        return values


async def initialize(root: Path, settings: InitialSettings) -> None:
    if await recover_publication(root):
        return
    saved = Deployment(
        secret=secrets.token_urlsafe(48),
        database_url=settings.postgres.url() if settings.postgres else None,
        admin_id=str(uuid4()),
    )
    engine = initial_engine(root, saved)
    store = WorkspaceConfigStore()
    pending = root / "deployment.pending"
    try:
        async with engine.begin() as connection:
            if connection.dialect.name == "sqlite":
                await connection.exec_driver_sql("BEGIN IMMEDIATE")
            if await connection.run_sync(lambda conn: inspect(conn).get_table_names()):
                raise OccupiedDatabase
            await connection.run_sync(upgrade)
            async with AsyncSession(bind=connection) as session:
                password_hash = await asyncio.to_thread(
                    PasswordHash.recommended().hash,
                    settings.password.get_secret_value(),
                )
                user = User(
                    id=saved.admin_id,
                    email=settings.email.lower(),
                    password_hash=password_hash,
                    is_admin=True,
                )
                session.add(user)
                await session.flush()
                await create_workspace(session, root, user, store, {})
                await session.commit()
            home = root / "shared-engine"
            database = await shared_database(root, saved.database_url)
            await store.initialize(home, home / "notes", database)
            await store.update(home, settings.engine_values())
            await asyncio.to_thread(private_write, pending, saved.model_dump_json())
            if connection.dialect.name == "sqlite":
                await asyncio.to_thread((root / "platform.db").chmod, 0o600)
    finally:
        await engine.dispose()
    await asyncio.to_thread(pending.replace, root / "deployment.json")


class InitializationService:
    def __init__(self, root: Path):
        self.root = root
        self.state = job_state(root)
        self.lock = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None
        self.finished = asyncio.Event()
        if self.state["status"] == "running":
            self.state["status"] = "interrupted"
            save_state(root, self.state["id"], "interrupted")

    async def start(self, data: InitialSettings) -> str | None:
        async with self.lock:
            if self.task and not self.task.done() or self.finished.is_set():
                return None
            job = str(uuid4())
            await asyncio.to_thread(save_state, self.root, job, "running")
            self.state = {"status": "running", "id": job}
            self.task = asyncio.create_task(self._run(job, data))
            return job

    async def _run(self, job: str, data: InitialSettings) -> None:
        status = "interrupted"
        try:
            async with asyncio.timeout(60):
                await initialize(self.root, data)
            status = "starting"
            self.finished.set()
        except OccupiedDatabase:
            status = "occupied"
        except (asyncpg.PostgresError, SQLAlchemyError, OSError, TimeoutError):
            status = "database" if data.postgres else "storage"
        except Exception:  # noqa: BLE001 - never expose credentials at the detached task boundary
            status = "failed"
        finally:
            self.state = {"status": status, "id": job}
            try:
                await asyncio.to_thread(save_state, self.root, job, status)
            except OSError:
                if not self.finished.is_set():
                    self.state["status"] = "storage"
