"""FastAPI application assembly and process lifecycle."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from basic_memory_platform.api import agent_mcp
from basic_memory_platform.api.admin import router as admin_router
from basic_memory_platform.api.agent_memory import router as memory_router
from basic_memory_platform.api.agents import router as agents_router
from basic_memory_platform.api.auth import router as auth_router
from basic_memory_platform.api.notes import router as notes_router
from basic_memory_platform.api.projects import router as projects_router
from basic_memory_platform.api.settings import router as settings_router
from basic_memory_platform.api.workspace import router as workspace_router
from basic_memory_platform.infrastructure.db.session import (
    DATA_ROOT,
    assert_database_current,
    engine,
)

PACKAGED_FRONTEND = Path(__file__).resolve().parent / "frontend"
DEVELOPMENT_FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
FRONTEND_DIST = (
    PACKAGED_FRONTEND
    if (PACKAGED_FRONTEND / "index.html").is_file()
    else DEVELOPMENT_FRONTEND
)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Validate the explicitly migrated database and release runtime resources."""
    await asyncio.to_thread(DATA_ROOT.mkdir, parents=True, exist_ok=True)
    await assert_database_current()
    from basic_memory_platform.api.dependencies import projects

    await projects.recover()
    from basic_memory_platform.application.indexing import IndexService
    from basic_memory_platform.application.installations import InstallationService
    from basic_memory_platform.manager import stop_workspace_apis

    installs = InstallationService(DATA_ROOT)
    await installs.recover()
    application.state.installations = installs
    application.state.indexing = IndexService(DATA_ROOT, projects)
    try:
        application.state.agent_mcp = agent_mcp.manager()
        async with application.state.agent_mcp.run():
            yield
    finally:
        await application.state.indexing.close()
        await installs.close()
        await stop_workspace_apis()
        await engine.dispose()


app = FastAPI(title="Basic Memory Control Plane", lifespan=lifespan)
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
):
    app.include_router(router)


def _validate_asset(asset_path: str) -> Path | None:
    asset = (FRONTEND_DIST / "assets" / asset_path).resolve()
    assets_root = (FRONTEND_DIST / "assets").resolve()
    if not asset.is_relative_to(assets_root) or not asset.is_file():
        return None
    return asset


@app.get("/app/{page:path}", include_in_schema=False)
@app.get("/admin/{page:path}", include_in_schema=False)
@app.get("/app", include_in_schema=False)
@app.get("/admin", include_in_schema=False)
@app.get("/login", include_in_schema=False)
@app.get("/", include_in_schema=False)
async def frontend_index() -> Response:
    """Serve the separately built frontend when it is available."""
    index = FRONTEND_DIST / "index.html"
    if await asyncio.to_thread(index.is_file):
        return FileResponse(index)
    return Response(
        "Frontend is not built. Run `pnpm --dir frontend build`.",
        status_code=503,
        media_type="text/plain",
    )


@app.get("/assets/{asset_path:path}", include_in_schema=False)
async def frontend_asset(asset_path: str) -> Response:
    asset = await asyncio.to_thread(_validate_asset, asset_path)
    if asset is None:
        raise HTTPException(404, "Asset not found")
    return FileResponse(asset)
