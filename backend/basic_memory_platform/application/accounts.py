"""Account creation and authentication use cases."""

import asyncio
from pathlib import Path

from pwdlib import PasswordHash
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basic_memory_platform.auth import token_for
from basic_memory_platform.infrastructure.config import WorkspaceConfigStore
from basic_memory_platform.infrastructure.db.models import (
    AccountProfile,
    Project,
    User,
    Workspace,
)
from basic_memory_platform.manager import provision_workspace_database


class AccountAlreadyExists(Exception):
    """An account already uses the submitted email address."""


class ProfileConflict(Exception):
    """Another session updated this account's profile."""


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

    async def profile(self, user: User) -> AccountProfile:
        async with self._sessions() as session:
            return await session.get(AccountProfile, user.id) or AccountProfile(
                user_id=user.id, display_name="", bio="", avatar_rgba="", version=0
            )

    async def save_profile(
        self, user: User, display_name: str, bio: str, avatar_rgba: str, version: int
    ) -> AccountProfile:
        async with self._sessions() as session:
            if version == 0:
                profile = AccountProfile(
                    user_id=user.id,
                    display_name=display_name,
                    bio=bio,
                    avatar_rgba=avatar_rgba,
                    version=1,
                )
                session.add(profile)
                try:
                    await session.flush()
                except IntegrityError as exc:
                    raise ProfileConflict from exc
            else:
                profile = await session.scalar(
                    update(AccountProfile)
                    .where(
                        AccountProfile.user_id == user.id,
                        AccountProfile.version == version,
                    )
                    .values(
                        display_name=display_name,
                        bio=bio,
                        avatar_rgba=avatar_rgba,
                        version=version + 1,
                    )
                    .returning(AccountProfile)
                )
                if profile is None:
                    raise ProfileConflict
            await session.commit()
            return profile
