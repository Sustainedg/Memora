"""HTTP routes for account creation, login, and the current account."""

from fastapi import APIRouter, Depends, HTTPException

from basic_memory_platform.application.accounts import (
    AccountAlreadyExists,
    AccountService,
    InvalidCredentials,
)
from basic_memory_platform.auth import authenticated_user
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.db.session import DATA_ROOT, sessions
from basic_memory_platform.schemas import Credentials, LoginCredentials

router = APIRouter(prefix="/api", tags=["accounts"])
account_service = AccountService(sessions, DATA_ROOT, workspace_configs)


@router.post("/register")
async def register(data: Credentials) -> dict[str, str]:
    try:
        access_token = await account_service.register(str(data.email), data.password)
    except AccountAlreadyExists as error:
        raise HTTPException(409, "Email already registered") from error
    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/login")
async def login(data: LoginCredentials) -> dict[str, str]:
    try:
        access_token = await account_service.login(str(data.email), data.password)
    except InvalidCredentials as error:
        raise HTTPException(401, "Invalid email or password") from error
    return {"access_token": access_token, "token_type": "bearer"}


@router.get("/me")
async def me(user: User = Depends(authenticated_user)) -> dict[str, object]:
    return {"id": user.id, "email": user.email, "is_admin": user.is_admin}
