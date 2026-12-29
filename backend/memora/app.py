"""FastAPI application assembly and process lifecycle."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response

from memora.api import agent_mcp
from memora.api.admin import router as admin_router
from memora.api.agent_memory import router as memory_router
from memora.api.agents import router as agents_router
from memora.api.auth import router as auth_router
from memora.api.frontend import router as frontend_router
from memora.api.notes import router as notes_router
from memora.api.projects import router as projects_router
from memora.api.settings import router as settings_router
from memora.api.updates import router as updates_router
from memora.api.workspace import router as workspace_router
from memora.application.installations import (
    InstallationBusy,
    should_auto_sync_engine,
)
from memora.application.installations import (
    set_auto_sync_default as set_auto_sync_default,
)
from memora.infrastructure.db.session import (
    DATA_ROOT,
    assert_database_current,
    engine,
    sessions,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Validate the explicitly migrated database and release runtime resources."""
    await asyncio.to_thread(DATA_ROOT.mkdir, parents=True, exist_ok=True)
    await assert_database_current()
    from memora.api.dependencies import projects
    from memora.application.projects import (
        ProjectPathViolation,
        ProjectRegistryUnavailable,
        ProjectStorageMissing,
    )

    # A missing or replaced project directory keeps its engine publication
    # refused, but it must never take down the management UI, authentication,
    # storage diagnostics or the recovery endpoints.
    for step, operation in (
        ("prepare_engine", projects.prepare_engine),
        ("recover", projects.recover),
        ("report_unmanaged", projects.report_unmanaged),
    ):
        try:
            await operation()
        except (
            ProjectRegistryUnavailable,
            ProjectStorageMissing,
            ProjectPathViolation,
            OSError,
            ValueError,
        ) as error:
            logger.warning("启动阶段 %s 未完成，稍后重试：%s", step, error)
    from memora.application.indexing import IndexService
    from memora.application.installations import InstallationService
    from memora.application.updates import UpdateService
    from memora.infrastructure.engines.factory import default_engine

    installs = InstallationService(DATA_ROOT, session_factory=sessions)
    await installs.recover()
    updates = UpdateService(DATA_ROOT)
    await updates.recover()
    application.state.installations = installs
    application.state.updates = updates
    application.state.indexing = IndexService(DATA_ROOT, projects)
    if should_auto_sync_engine():
        try:
            await installs.ensure_pinned_engine()
        except (InstallationBusy, OSError) as error:
            logger.warning("启动自动同步引擎跳过：%s", type(error).__name__)
    try:
        application.state.agent_mcp = agent_mcp.manager()
        async with application.state.agent_mcp.run():
            yield
    finally:
        await application.state.indexing.close()
        await installs.close()
        await updates.close()
        await default_engine(DATA_ROOT).runtime.stop_all()
        await engine.dispose()


app = FastAPI(title="Memora", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
    # Pydantic's input and context may contain whole credential-bearing objects.
    return JSONResponse(
        status_code=422,
        content={"detail": "请求参数不正确，请检查必填项和格式。"},
        headers={"Cache-Control": "no-store"},
    )


for router in (
    auth_router,
    admin_router,
    agents_router,
    memory_router,
    agent_mcp.router,
    settings_router,
    projects_router,
    notes_router,
    workspace_router,
    updates_router,
    frontend_router,
):
    app.include_router(router)


@app.get("/initialize", include_in_schema=False)
async def setup_complete() -> RedirectResponse:
    return RedirectResponse("/admin", headers={"Cache-Control": "no-store"})


@app.get("/api/bootstrap")
async def initialized(response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ready"}
