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
#: Unhashed icons copied verbatim from ``frontend/public``. A day of caching
#: keeps them fresh without a request on every page load.
PUBLIC_CACHE_CONTROL = "public, max-age=86400"

#: Root-level files that ``vite build`` copies from ``frontend/public`` into the
#: build output. They must be served explicitly: the SPA routes below only match
#: application paths, so a bare ``/favicon.svg`` would otherwise 404.
PUBLIC_FILES = {
    "favicon.svg": "image/svg+xml",
    "favicon.ico": "image/x-icon",
    "favicon-32.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "logo.svg": "image/svg+xml",
}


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


async def _serve_public(filename: str) -> Response:
    media_type = PUBLIC_FILES[filename]
    path = FRONTEND_DIST / filename
    if not await asyncio.to_thread(path.is_file):
        raise HTTPException(404, "Asset not found")
    return FileResponse(
        path, media_type=media_type, headers={"Cache-Control": PUBLIC_CACHE_CONTROL}
    )


def _public_endpoint(filename: str):
    async def endpoint() -> Response:
        return await _serve_public(filename)

    return endpoint


# Exact-path routes (no catch-all) so they cannot shadow application routes.
for _public_name in PUBLIC_FILES:
    router.add_api_route(
        f"/{_public_name}",
        _public_endpoint(_public_name),
        methods=["GET"],
        include_in_schema=False,
    )
