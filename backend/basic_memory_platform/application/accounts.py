"""Account creation and authentication use cases."""

import asyncio
from pathlib import Path

from pwdlib import PasswordHash
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basic_memory_platform.auth import token_for
from basic_memory_platform.infrastructure.config import WorkspaceConfigStore
from basic_memory_platform.infrastructure.db.models import Project, User, Workspace
from basic_memory_platform.manager import provision_workspace_database


class AccountAlreadyExists(Exception):
    """An account already uses the submitted email address."""


class InvalidCredentials(Exception):
    """The email and password do not identify an account."""


class AccountService:
    """Coordinate user creation, workspace provisioning, and login."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        data_root: Path,
        config_store: WorkspaceConfigStore,
    ) -> None:
        self._sessions = session_factory
        self._data_root = data_root
        self._config_store = config_store
        self._passwords = PasswordHash.recommended()
        self._registration_lock = asyncio.Lock()

    async def register(self, email: str, password: str) -> str:
        normalized_email = email.lower()
        async with self._registration_lock, self._sessions() as session:
            exists = await session.scalar(
                select(User.id).where(User.email == normalized_email)
            )
            if exists:
                raise AccountAlreadyExists
            first_account = (
                await session.scalar(select(func.count()).select_from(User)) == 0
            )
            user = User(
                email=normalized_email,
                password_hash=await asyncio.to_thread(self._passwords.hash, password),
                is_admin=first_account,
            )
            session.add(user)
            await session.flush()

            home = self._data_root / "users" / user.id
            notes_root = await asyncio.to_thread((home / "notes").resolve)
            database_settings = await provision_workspace_database(user.id)
            database_settings.pop("database_name", None)
            await self._config_store.initialize(home, notes_root, database_settings)

            workspace = Workspace(owner_id=user.id, data_dir=str(home))
            session.add(workspace)
            await session.flush()
            session.add(
                Project(
                    workspace_id=workspace.id,
                    name="Personal",
                    memory_project_name="main",
                    root_path=str(notes_root),
                    is_default=True,
                    visibility="user_private",
                    state="active",
                )
            )
            await session.commit()
            return token_for(user)

    async def login(self, email: str, password: str) -> str:
        async with self._sessions() as session:
            user = await session.scalar(select(User).where(User.email == email.lower()))
            if user is None:
                raise InvalidCredentials
            valid = await asyncio.to_thread(
                self._passwords.verify, password, user.password_hash
            )
            if not valid:
                raise InvalidCredentials
            return token_for(user)
