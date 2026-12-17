"""HTTP routes for user-scoped Basic Memory settings."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from basic_memory_platform.application.embedding import (
    EmbeddingCheckFailed,
    EmbeddingRuntimeUnavailable,
    EmbeddingService,
)
from basic_memory_platform.application.workspace_settings import (
    WORKSPACE_SETTING_BOUNDS,
    WORKSPACE_SETTING_CHOICES,
    WORKSPACE_SETTING_DEFAULTS,
    validate_workspace_settings,
)
from basic_memory_platform.auth import authenticated_user, user_workspace
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.db.session import DATA_ROOT
from basic_memory_platform.schemas import EmbeddingSettings, SettingsUpdate

router = APIRouter(prefix="/api/setup", tags=["settings"])
embedding_service = EmbeddingService(DATA_ROOT)


@router.post("/embedding/test")
async def test_embedding(
    settings: EmbeddingSettings,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    home = Path(workspace.data_dir)
    config = await workspace_configs.read(home)
    saved_key = config.get("semantic_embedding_api_key")
    if (
        isinstance(saved_key, str)
        and saved_key
        and not settings.api_key
        and not settings.clear_api_key
    ):
        settings = settings.model_copy(update={"api_key": saved_key})
    try:
        await embedding_service.check(home, settings.model_dump())
    except EmbeddingRuntimeUnavailable as error:
        raise HTTPException(
            409, "Install Basic Memory before testing an embedding provider"
        ) from error
    except EmbeddingCheckFailed as error:
        raise HTTPException(
            502, "Embedding connection failed; verify provider settings"
        ) from error
    return {"status": "connected"}


@router.put("/embedding")
async def save_embedding(
    settings: EmbeddingSettings,
    user: User = Depends(authenticated_user),
) -> dict[str, str]:
    workspace = await user_workspace(user)
    changes, remove_keys = _embedding_changes(settings)
    await workspace_configs.update(
        Path(workspace.data_dir), changes, remove_keys=remove_keys
    )
    return {"status": "saved"}


@router.get("/embedding")
async def embedding_settings(
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    workspace = await user_workspace(user)
    config = await workspace_configs.read(Path(workspace.data_dir))
    if not config:
        return {
            "configured": False,
            "provider": "fastembed",
            "model": "BAAI/bge-small-en-v1.5",
            "key_saved": False,
        }
    return {
        "configured": "semantic_embedding_model" in config,
        "provider": config.get("semantic_embedding_provider", "fastembed"),
        "model": config.get("semantic_embedding_model", "BAAI/bge-small-en-v1.5"),
        "api_base": config.get("semantic_embedding_api_base"),
        "dimensions": config.get("semantic_embedding_dimensions"),
        "key_saved": bool(config.get("semantic_embedding_api_key")),
    }


@router.get("/config")
async def workspace_settings(
    user: User = Depends(authenticated_user),
) -> dict[str, object]:
    workspace = await user_workspace(user)
    config = await workspace_configs.read(Path(workspace.data_dir))
    values = {
        key: config.get(key, default)
        for key, default in WORKSPACE_SETTING_DEFAULTS.items()
    }
    values["reranker_api_base"] = config.get("reranker_api_base")
    values["database_backend"] = config.get("database_backend", "sqlite")
    values["database_url_configured"] = bool(config.get("database_url"))
    values["semantic_embedding_api_key_configured"] = bool(
        config.get("semantic_embedding_api_key")
    )
    values["reranker_api_key_configured"] = bool(config.get("reranker_api_key"))
    return {
        **values,
        "overrides": [k for k in WORKSPACE_SETTING_DEFAULTS if k in config],
        "schema": {
            k: {
                "default": v,
                "choices": sorted(WORKSPACE_SETTING_CHOICES.get(k, set())),
                "bounds": WORKSPACE_SETTING_BOUNDS.get(k),
            }
            for k, v in WORKSPACE_SETTING_DEFAULTS.items()
        },
        "editable_settings": {key: values[key] for key in WORKSPACE_SETTING_DEFAULTS},
    }


@router.put("/config")
async def save_workspace_settings(
    values: dict[str, object], user: User = Depends(authenticated_user)
) -> dict[str, str]:
    try:
        clean = validate_workspace_settings(values)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    workspace = await user_workspace(user)
    await workspace_configs.update(Path(workspace.data_dir), clean)
    return {"status": "saved"}


def _embedding_changes(
    settings: EmbeddingSettings,
) -> tuple[dict[str, object], tuple[str, ...]]:
    changes: dict[str, object] = {
        "semantic_embedding_provider": settings.provider,
        "semantic_embedding_model": settings.model,
        "semantic_embedding_api_base": settings.api_base,
        "semantic_embedding_dimensions": settings.dimensions,
    }
    if settings.api_key and not settings.clear_api_key:
        changes["semantic_embedding_api_key"] = settings.api_key
    remove_keys = ("semantic_embedding_api_key",) if settings.clear_api_key else ()
    return changes, remove_keys


@router.put("/settings")
async def save_settings(
    data: SettingsUpdate, user: User = Depends(authenticated_user)
) -> dict[str, str]:
    """Validate the complete change set before one atomic file replacement."""
    workspace = await user_workspace(user)
    try:
        changes = validate_workspace_settings(data.values)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    remove: tuple[str, ...] = ()
    if data.embedding:
        model, remove = _embedding_changes(data.embedding)
        changes.update(model)
    if "reranker_api_base" in data.model_fields_set:
        changes["reranker_api_base"] = data.reranker_api_base or None
    if data.clear_reranker_key:
        remove += ("reranker_api_key",)
    elif data.reranker_api_key:
        changes["reranker_api_key"] = data.reranker_api_key
    await workspace_configs.update(
        Path(workspace.data_dir), changes, remove_keys=remove
    )
    return {"status": "saved"}
