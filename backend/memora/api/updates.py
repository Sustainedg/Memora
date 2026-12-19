"""Administrator-only routes for upgrading the platform in place."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from memora.application.updates import (
    UpdateBusy,
    UpdateJob,
    UpdateService,
)
from memora.auth import administrator
from memora.infrastructure.db.models import User
from memora.infrastructure.runtime.releases import ReleaseError

router = APIRouter(prefix="/api", tags=["platform upgrade"])

VERSION = r"^[0-9]+(\.[0-9]+)*$"


def _service(request: Request) -> UpdateService:
    return request.app.state.updates


@router.get("/admin/update")
async def overview(
    response: Response,
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return await service.overview()


@router.get("/admin/update/check")
async def check(
    response: Response,
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await service.check()
    except ReleaseError as error:
        raise HTTPException(502, str(error)) from error


@router.get("/admin/update/job")
async def job(
    response: Response,
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
) -> UpdateJob | None:
    response.headers["Cache-Control"] = "no-store"
    return service.current


@router.post("/admin/update/install", status_code=202)
async def install(
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
    version: str | None = Query(default=None, pattern=VERSION, max_length=32),
) -> UpdateJob:
    try:
        return await service.install(version)
    except UpdateBusy as error:
        raise HTTPException(409, "升级任务正在进行中。") from error
    except OSError as error:
        raise HTTPException(503, "无法保存升级任务状态。") from error


@router.post("/admin/update/rollback", status_code=202)
async def rollback(
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
    version: str = Query(pattern=VERSION, max_length=32),
) -> UpdateJob:
    try:
        return await service.rollback(version)
    except UpdateBusy as error:
        raise HTTPException(409, "升级任务正在进行中。") from error
    except OSError as error:
        raise HTTPException(503, "无法保存升级任务状态。") from error


@router.post("/admin/update/restart", status_code=202)
async def restart(
    service: UpdateService = Depends(_service),
    _: User = Depends(administrator),
) -> dict[str, str]:
    await service.restart()
    return {"status": "restarting"}
