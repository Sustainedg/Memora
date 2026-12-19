"""HTTP routes for user-scoped Basic Memory settings."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from basic_memory_platform.application.embedding import (
    DimensionMismatch,
    EmbeddingCheckFailed,
    EmbeddingRuntimeUnavailable,
)
from basic_memory_platform.application.indexing import (
    IndexBusy,
    IndexScope,
    IndexService,
    InvalidSettings,
)
from basic_memory_platform.application.workspace_settings import (
    WORKSPACE_SETTING_BOUNDS,
    WORKSPACE_SETTING_CHOICES,
    WORKSPACE_SETTING_DEFAULTS,
    validate_workspace_settings,
)
from basic_memory_platform.auth import administrator, authenticated_user, user_workspace
from basic_memory_platform.infrastructure.config import workspace_configs
from basic_memory_platform.infrastructure.db.models import User
from basic_memory_platform.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
)
from basic_memory_platform.schemas import EmbeddingSettings, SettingsUpdate
from basic_memory_platform.settings import DATA_ROOT

router = APIRouter(
    prefix="/api/admin/engine/setup" if shared_engine() else "/api/setup",
    tags=["settings"],
)


async def settings_scope(
    response: Response, user: User = Depends(authenticated_user)
) -> IndexScope:
    response.headers["Cache-Control"] = "no-store"
    if shared_engine():
        await administrator(user)
        return SharedEngine(str(DATA_ROOT / "shared-engine"))
    return await user_workspace(user)


@router.post("/embedding/test")
async def test_embedding(
    request: Request,
    settings: EmbeddingSettings,
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, str]:
    try:
        await request.app.state.indexing.test(workspace, *_embedding_changes(settings))
    except IndexBusy as error:
        raise HTTPException(409, "引擎正在维护") from error
    except InvalidSettings as error:
        raise HTTPException(422, str(error)) from error
    except TimeoutError as error:
        raise HTTPException(504, "模型验证超时") from error
    except EmbeddingRuntimeUnavailable as error:
        raise HTTPException(
            409, "Install Basic Memory before testing an embedding provider"
        ) from error
    except DimensionMismatch as error:
        raise HTTPException(422, "模型返回维度不匹配，请核对维度") from error
    except EmbeddingCheckFailed as error:
        raise HTTPException(
            502, "模型验证失败，请检查连接、密钥、模型名称和输出维度"
        ) from error
    return {"status": "connected"}


@router.put("/embedding")
async def save_embedding(
    request: Request,
    response: Response,
    settings: EmbeddingSettings,
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, str]:
    changes, remove_keys = _embedding_changes(settings)
    return await _save(
        request.app.state.indexing,
        response,
        workspace,
        settings,
        changes,
        remove_keys,
    )


async def _save(
    service: IndexService,
    response: Response,
    workspace: IndexScope,
    settings: EmbeddingSettings | None,
    changes: dict[str, object],
    remove: tuple[str, ...],
) -> dict[str, str]:
    try:
        job = await service.save_settings(
            workspace, changes, remove, bool(settings and settings.rebuild)
        )
    except InvalidSettings as error:
        raise HTTPException(422, str(error)) from error
    except IndexBusy as error:
        raise HTTPException(409, str(error) or "引擎正在维护，请稍后重试") from error
    except OSError as error:
        raise HTTPException(
            503, "无法保存设置或索引任务，请检查存储空间和权限"
        ) from error
    if job:
        response.status_code = 202
        return {"status": "queued", "id": job.id}
    return {"status": "saved"}


@router.get("/embedding")
async def embedding_settings(
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, object]:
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
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, object]:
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
    request: Request,
    response: Response,
    values: dict[str, object],
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, str]:
    try:
        clean = validate_workspace_settings(values)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return await _save(request.app.state.indexing, response, workspace, None, clean, ())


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
    request: Request,
    response: Response,
    data: SettingsUpdate,
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, str]:
    """Validate the complete change set before one atomic file replacement."""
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
    return await _save(
        request.app.state.indexing,
        response,
        workspace,
        data.embedding,
        changes,
        remove,
    )
