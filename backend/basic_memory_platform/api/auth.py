"""HTTP routes for account creation, login, and the current account."""

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from basic_memory_platform.application.accounts import (
    AccountAlreadyExists,
    AccountService,
    InvalidCredentials,
    ProfileConflict,
)
from basic_memory_platform.auth import authenticated_user
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.db.session import DATA_ROOT, sessions
from basic_memory_platform.infrastructure.runtime.layout import shared_engine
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
    return {
        "id": user.id,
        "email": user.email,
        "is_admin": user.is_admin,
        "shared_engine": shared_engine(),
    }


class Profile(BaseModel):
    model_config = ConfigDict(
        extra="forbid", from_attributes=True, str_strip_whitespace=True
    )
    display_name: str = Field(max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")
    bio: str = Field(max_length=280)
    # 96 x 96 RGBA bytes encoded as unpadded base64. No image parser or remote URLs.
    avatar_rgba: str = Field(max_length=49152, pattern=r"^[A-Za-z0-9+/]*$")
    version: int = Field(strict=True, ge=0, le=2147483646)


@router.get("/me/profile")
async def my_profile(
    response: Response, user: User = Depends(authenticated_user)
) -> Profile:
    response.headers["Cache-Control"] = "no-store"
    return Profile.model_validate(await account_service.profile(user))


@router.put("/me/profile")
async def update_profile(
    data: Profile, response: Response, user: User = Depends(authenticated_user)
) -> Profile:
    response.headers["Cache-Control"] = "no-store"
    if len(data.avatar_rgba) not in (0, 49152):
        raise HTTPException(422, "头像尺寸无效")
    try:
        saved = await account_service.save_profile(
            user, data.display_name, data.bio, data.avatar_rgba, data.version
        )
    except ProfileConflict as error:
        raise HTTPException(409, "资料已在其他页面更新，请重新加载") from error
    return Profile.model_validate(saved)
