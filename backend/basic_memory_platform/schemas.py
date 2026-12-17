"""Validated HTTP request and response schemas."""

from pydantic import BaseModel, EmailStr, Field


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=9, max_length=256)


class LoginCredentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class NoteWrite(BaseModel):
    content: str = Field(max_length=2_000_000)
    expected_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class EmbeddingSettings(BaseModel):
    provider: str = Field(pattern="^(fastembed|openai)$")
    model: str = Field(min_length=1, max_length=200)
    api_base: str | None = Field(default=None, max_length=1000)
    api_key: str | None = Field(default=None, max_length=2000)
    dimensions: int | None = Field(default=None, gt=0, le=65536)
    clear_api_key: bool = False


class ProjectCreate(BaseModel):
    request_id: str | None = Field(default=None, pattern="^[a-f0-9-]{36}$")
    name: str = Field(min_length=1, max_length=64)


class ProjectResponse(BaseModel):
    id: str
    name: str
    is_default: bool
    visibility: str
    state: str
    created_at: str | None


class SettingsUpdate(BaseModel):
    values: dict[str, object]
    embedding: EmbeddingSettings | None = None
    reranker_api_base: str | None = Field(None, max_length=1000)
    reranker_api_key: str | None = Field(None, max_length=2000)
    clear_reranker_key: bool = False
