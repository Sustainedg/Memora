"""Static client shared by first-run setup and the main application."""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

router = APIRouter()
PACKAGED_FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
DEVELOPMENT_FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "dist"
FRONTEND_DIST = (
    PACKAGED_FRONTEND
    if (PACKAGED_FRONTEND / "index.html").is_file()
    else DEVELOPMENT_FRONTEND
)

#: The entry document names the hashed bundles, so it must never be served from
#: a browser cache. Without this header a browser applies heuristic freshness
#: to the response and keeps the previous release of the interface.
INDEX_CACHE_CONTROL = "no-cache"
#: Bundles carry a content hash in their name, so they never change.
ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _validate_asset(asset_path: str) -> Path | None:
    asset = (FRONTEND_DIST / "assets" / asset_path).resolve()
    assets_root = (FRONTEND_DIST / "assets").resolve()
    if not asset.is_relative_to(assets_root) or not asset.is_file():
        return None
    return asset


@router.get("/app/{page:path}", include_in_schema=False)
@router.get("/admin/{page:path}", include_in_schema=False)
@router.get("/app", include_in_schema=False)
@router.get("/admin", include_in_schema=False)
@router.get("/login", include_in_schema=False)
@router.get("/", include_in_schema=False)
async def frontend_index() -> Response:
    """Serve the separately built frontend when it is available."""
    index = FRONTEND_DIST / "index.html"
    if await asyncio.to_thread(index.is_file):
        return FileResponse(index, headers={"Cache-Control": INDEX_CACHE_CONTROL})
    return Response(
        "Frontend is not built. Run `pnpm --dir frontend build`.",
        status_code=503,
        media_type="text/plain",
    )


@router.get("/assets/{asset_path:path}", include_in_schema=False)
async def frontend_asset(asset_path: str) -> Response:
    asset = await asyncio.to_thread(_validate_asset, asset_path)
    if asset is None:
        raise HTTPException(404, "Asset not found")
    return FileResponse(asset, headers={"Cache-Control": ASSET_CACHE_CONTROL})
