"""Human account authentication and Workspace ownership dependencies."""

from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from basic_memory_platform.infrastructure.db.models import User, Workspace
from basic_memory_platform.infrastructure.db.session import sessions
from basic_memory_platform.settings import SECRET

bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def token_for(user: User) -> str:
    expiry = datetime.now(UTC) + timedelta(hours=12)
    return jwt.encode({"sub": user.id, "exp": expiry}, SECRET, algorithm="HS256")


async def authenticated_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> User:
    if credentials is None:
        raise _unauthorized("Not authenticated")
    try:
        claims = jwt.decode(credentials.credentials, SECRET, algorithms=["HS256"])
        user_id = str(claims["sub"])
    except (jwt.PyJWTError, KeyError, TypeError) as error:
        raise _unauthorized("Invalid access token") from error
    async with sessions() as session:
        user = await session.get(User, user_id)
    if user is None:
        raise _unauthorized("Account no longer exists")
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
