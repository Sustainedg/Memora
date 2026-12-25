"""HTTP routes for user-scoped Basic Memory settings."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from memora.application.indexing import (
    IndexBusy,
    IndexScope,
    IndexService,
    InvalidSettings,
)
from memora.auth import administrator, authenticated_user, user_workspace
from memora.domain.engine import (
    EngineEmbeddingDimensionError,
    EngineEmbeddingError,
    EngineUnavailableError,
)
from memora.infrastructure.db.models import User
from memora.infrastructure.runtime.layout import (
    SharedEngine,
    shared_engine,
    shared_scope,
)
from memora.schemas import EmbeddingSettings, SettingsUpdate
from memora.settings import DATA_ROOT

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
        return shared_scope(DATA_ROOT)
    return await user_workspace(user)


def _knowledge_engine():
    from memora.api.dependencies import projects as project_service

    return project_service.engine


def _engine_scope(engine: object, scope: IndexScope):
    if isinstance(scope, SharedEngine):
        return engine.shared_scope()  # type: ignore[attr-defined]
    return engine.scope_for_workspace(scope)  # type: ignore[attr-defined]


def _reject_switch_maintenance() -> None:
    if _knowledge_engine().runtime.is_switch_maintenance_active():
        raise HTTPException(409, "引擎切换维护中，暂不接受写入，请稍后重试")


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
    except EngineUnavailableError as error:
        raise HTTPException(
            409, "Install Basic Memory before testing an embedding provider"
        ) from error
    except EngineEmbeddingDimensionError as error:
        raise HTTPException(422, "模型返回维度不匹配，请核对维度") from error
    except EngineEmbeddingError as error:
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
    _reject_switch_maintenance()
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
    engine = _knowledge_engine()
    return await engine.config.read_embedding_view(_engine_scope(engine, workspace))


@router.get("/config")
async def workspace_settings(
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, object]:
    engine = _knowledge_engine()
    return await engine.config.read_settings_view(_engine_scope(engine, workspace))


@router.put("/config")
async def save_workspace_settings(
    request: Request,
    response: Response,
    values: dict[str, object],
    workspace: IndexScope = Depends(settings_scope),
) -> dict[str, str]:
    _reject_switch_maintenance()
    engine = _knowledge_engine()
    try:
        clean = engine.config.validate_settings(values)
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
    _reject_switch_maintenance()
    engine = _knowledge_engine()
    try:
        changes = engine.config.validate_settings(data.values)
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
