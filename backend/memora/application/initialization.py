"""One-shot installation for a new shared platform."""

import asyncio
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4

import asyncpg
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator
from sqlalchemy import URL, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from memora.application.provisioning import (
    add_initial_ownership_evidence,
    add_workspace_rows,
    publish_workspace_files,
)
from memora.infrastructure.config import WorkspaceConfigStore
from memora.infrastructure.db.initialization import (
    OccupiedDatabase,
    initial_engine,
    recover_publication,
    shared_database,
)
from memora.infrastructure.db.migrations import upgrade
from memora.infrastructure.db.models import User
from memora.infrastructure.deployment import (
    Deployment,
    PendingInstallation,
    job_state,
    private_write,
    save_state,
)
from memora.infrastructure.project_storage import (
    SharedEngineStorage,
    ensure_shared_layout,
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
    model: Literal["zh", "en", "openai", "custom"]
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=2000)
    api_base: str | None = Field(default=None, max_length=1000)
    embedding_model: str | None = Field(default=None, max_length=200)
    dimensions: int | None = Field(default=None, gt=0, le=65536)
    rerank: bool

    @field_validator("api_base")
    @classmethod
    def _service_address(cls, value: str | None) -> str | None:
        """Accept only absolute http(s) endpoints for a remote provider."""
        if value is None:
            return None
        address = value.strip()
        if not address:
            return None
        if len(address) > 1000 or any(character.isspace() for character in address):
            raise ValueError("API 地址格式不正确")
        if not address.startswith(("http://", "https://")):
            raise ValueError("API 地址必须以 http:// 或 https:// 开头")
        return address

    def engine_values(self) -> dict[str, object]:
        model, dimensions = {
            "zh": ("BAAI/bge-small-zh-v1.5", 512),
            "en": ("BAAI/bge-small-en-v1.5", 384),
            "openai": ("text-embedding-3-small", 1536),
        }.get(self.model, (self.embedding_model or "", self.dimensions or 0))
        values: dict[str, object] = {
            "semantic_embedding_provider": "openai"
            if self.model in {"openai", "custom"}
            else "fastembed",
            "semantic_embedding_model": model,
            "semantic_embedding_dimensions": dimensions,
            "reranker_enabled": self.rerank,
            "reranker_provider": "fastembed",
            "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
        }
        if self.model in {"openai", "custom"}:
            if self.api_base:
                values["semantic_embedding_api_base"] = self.api_base
            if self.api_key:
                values["semantic_embedding_api_key"] = self.api_key.get_secret_value()
        return values


def engine_requirement(settings: InitialSettings) -> str | None:
    """Explain why the chosen retrieval model cannot be used, if it cannot.

    Local models never talk to a remote service, so an API key is rejected for
    them. The OpenAI mode may use the official endpoint or a compatible relay,
    and the custom mode always requires an explicit address, model name and
    output dimension because the platform cannot guess them.
    """
    key = settings.api_key.get_secret_value().strip() if settings.api_key else ""
    if settings.model == "openai":
        return None if key else "请填写 OpenAI API 密钥。"
    if settings.model == "custom":
        if not settings.api_base:
            return "请填写向量服务的 API 地址。"
        if not settings.embedding_model or not settings.embedding_model.strip():
            return "请填写向量模型的名称。"
        if not settings.dimensions:
            return "请填写向量模型的输出维度。"
        return None if key else "请填写向量服务的 API 密钥。"
    return "本地模型不需要 API 密钥。" if key else None


async def _committed(engine: AsyncEngine, root: Path) -> bool:
    """Whether the platform database already holds committed tables.

    The question is asked of the database the installation actually targets,
    so a PostgreSQL attempt is never judged by the local SQLite file.
    """
    try:
        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda conn: inspect(conn).get_table_names()
            )
    except (SQLAlchemyError, OSError):
        # An unreadable database is treated as already holding state, which is
        # the safe direction: the retry is refused instead of overwriting it.
        return True
    return bool(tables)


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
    record = PendingInstallation(
        secret=saved.secret,
        database_url=saved.database_url,
        admin_id=saved.admin_id,
        engine=settings.engine_values(),
    )
    try:
        try:
            async with engine.begin() as connection:
                dialect = connection.dialect.name
                if dialect == "sqlite":
                    await connection.exec_driver_sql("BEGIN IMMEDIATE")
                if await connection.run_sync(
                    lambda conn: inspect(conn).get_table_names()
                ):
                    raise OccupiedDatabase
                # Nothing has changed yet: the record is written only once the
                # connection succeeded, so a failed connect can be retried with
                # a different configuration instead of being resumed.
                await asyncio.to_thread(
                    private_write, pending, record.model_dump_json()
                )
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
                    storage, project_root, project = await add_workspace_rows(
                        session, root, user
                    )
                    initial_identity = (
                        project.workspace_id,
                        project.id,
                        project.directory_name or "",
                    )
                    await session.commit()
        except OccupiedDatabase:
            # The record describes an installation that never started.
            await asyncio.to_thread(pending.unlink, True)
            raise
        except (SQLAlchemyError, OSError) as error:
            # The connection or the transaction failed before anything was
            # committed, so the record must not lock the next attempt.
            if not await _committed(engine, root):
                await asyncio.to_thread(pending.unlink, True)
            raise error
        await publish_workspace_files(store, storage, project_root, {})
        async with AsyncSession(engine) as session:
            await add_initial_ownership_evidence(
                session, *initial_identity, project_root
            )
            await session.commit()
        shared = SharedEngineStorage.for_root(root)
        await asyncio.to_thread(ensure_shared_layout, shared)
        database = await shared_database(root, saved.database_url)
        await store.initialize(shared, shared.main_root, database)
        await store.update(shared, settings.engine_values())
        if dialect == "sqlite":
            await asyncio.to_thread((root / "platform.db").chmod, 0o600)
    finally:
        await engine.dispose()
    await asyncio.to_thread(
        private_write, root / "deployment.json", saved.model_dump_json()
    )
    await asyncio.to_thread(pending.unlink, True)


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
