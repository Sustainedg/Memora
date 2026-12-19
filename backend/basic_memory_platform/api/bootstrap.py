"""This application runs only until an administrator provisions the platform."""

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from basic_memory_platform.api.frontend import frontend_asset, frontend_index
from basic_memory_platform.application.initialization import (
    InitializationService,
    InitialSettings,
)

LOCAL = {"127.0.0.1", "::1", "localhost"}


def bootstrap_app(root: Path, host: str, shutdown: Callable[[], None]) -> FastAPI:
    service = InitializationService(root)
    code = (root / "setup.code").read_text("utf8").strip()

    async def transition() -> None:
        await service.finished.wait()
        shutdown()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        watcher = asyncio.create_task(transition())
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            if service.task:
                await service.task

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def needs_code(request: Request) -> bool:
        return not (
            host in LOCAL
            and request.client
            and request.client.host in LOCAL
            and request.url.hostname in LOCAL
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"detail": "请检查邮箱、密码和数据库或模型参数。"}
        )

    @app.get("/api/bootstrap")
    async def status(request: Request, response: Response) -> dict[str, str | bool]:
        response.headers["Cache-Control"] = "no-store"
        return {**service.state, "requires_code": needs_code(request)}

    @app.post("/api/bootstrap", status_code=202)
    async def begin(
        request: Request,
        data: InitialSettings,
        x_setup_code: str = Header(default="", max_length=128),
    ) -> dict[str, str]:
        origin = request.headers.get("origin")
        if origin not in {
            f"http://{request.headers.get('host')}",
            f"https://{request.headers.get('host')}",
        } or request.headers.get("sec-fetch-site") not in {None, "same-origin"}:
            raise HTTPException(403, "请从本站初始化页面提交。")
        if needs_code(request) and (
            not code or not secrets.compare_digest(x_setup_code.encode(), code.encode())
        ):
            raise HTTPException(
                403, "安装码不正确，请查看服务器数据目录中的 setup.code。"
            )
        if (data.model == "openai") != bool(
            data.api_key and data.api_key.get_secret_value().strip()
        ):
            raise HTTPException(422, "请选择本地模型或填写 OpenAI API 密钥。")
        try:
            job = await service.start(data)
        except OSError as error:
            raise HTTPException(
                503, "无法保存初始化任务，请检查数据目录权限。"
            ) from error
        if not job:
            raise HTTPException(409, "初始化正在进行。")
        return {"id": job}

    @app.get("/")
    @app.get("/login")
    @app.get("/app")
    @app.get("/admin")
    @app.get("/admin/{page:path}")
    @app.get("/app/{page:path}")
    async def landing() -> RedirectResponse:
        return RedirectResponse("/initialize", headers={"Cache-Control": "no-store"})

    app.get("/initialize")(frontend_index)
    app.get("/assets/{asset_path:path}")(frontend_asset)
    return app
