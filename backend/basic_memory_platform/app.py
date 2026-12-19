"""FastAPI application assembly and process lifecycle."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response

from basic_memory_platform.api import agent_mcp
from basic_memory_platform.api.admin import router as admin_router
from basic_memory_platform.api.agent_memory import router as memory_router
from basic_memory_platform.api.agents import router as agents_router
from basic_memory_platform.api.auth import router as auth_router
from basic_memory_platform.api.frontend import router as frontend_router
from basic_memory_platform.api.notes import router as notes_router
from basic_memory_platform.api.projects import router as projects_router
from basic_memory_platform.api.settings import router as settings_router
from basic_memory_platform.api.updates import router as updates_router
from basic_memory_platform.api.workspace import router as workspace_router
from basic_memory_platform.infrastructure.db.session import (
    DATA_ROOT,
    assert_database_current,
    engine,
)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Validate the explicitly migrated database and release runtime resources."""
    await asyncio.to_thread(DATA_ROOT.mkdir, parents=True, exist_ok=True)
    await assert_database_current()
    from basic_memory_platform.api.dependencies import projects

    await projects.prepare_engine()
    await projects.recover()
    from basic_memory_platform.application.indexing import IndexService
    from basic_memory_platform.application.installations import InstallationService
    from basic_memory_platform.application.updates import UpdateService
    from basic_memory_platform.manager import stop_workspace_apis

    installs = InstallationService(DATA_ROOT)
    await installs.recover()
    updates = UpdateService(DATA_ROOT)
    await updates.recover()
    application.state.installations = installs
    application.state.updates = updates
    application.state.indexing = IndexService(DATA_ROOT, projects)
    try:
        application.state.agent_mcp = agent_mcp.manager()
        async with application.state.agent_mcp.run():
            yield
    finally:
        await application.state.indexing.close()
        await installs.close()
        await updates.close()
        await stop_workspace_apis()
        await engine.dispose()


app = FastAPI(title="Basic Memory Control Plane", lifespan=lifespan)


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
    return RedirectResponse("/admin/engine", headers={"Cache-Control": "no-store"})


@app.get("/api/bootstrap")
async def initialized(response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ready"}
