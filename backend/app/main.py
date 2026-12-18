"""顺路罗盘 EnRoute 后端入口。"""
import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config
from .db import init_db
from .deps import get_current_user
from .services.providers.base import ProviderError
from .api import (
    analysis_api,
    collected_api,
    auth_api,
    common,
    compare_api,
    config_api,
    insert_contour_api,
    orders_api,
    places_api,
    routing_api,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="顺路罗盘 EnRoute", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    # 局域网工具：无 Cookie 凭据，登录态走 Authorization: Bearer 头，放行任意来源（生产部署请收紧）
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ProviderError)
async def provider_error_handler(_: Request, exc: ProviderError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(HTTPException)
async def http_error_handler(_: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.on_event("startup")
def on_startup():
    init_db()


# 业务接口统一要求登录（/api/auth/* 与 /api/health 除外）
_auth = [Depends(get_current_user)]

app.include_router(auth_api.router)
app.include_router(config_api.router, dependencies=_auth)
app.include_router(places_api.router, dependencies=_auth)
app.include_router(orders_api.router, dependencies=_auth)
app.include_router(routing_api.router, dependencies=_auth)
app.include_router(analysis_api.router, dependencies=_auth)
app.include_router(collected_api.router, dependencies=_auth)
app.include_router(compare_api.router, dependencies=_auth)
app.include_router(insert_contour_api.router, dependencies=_auth)
app.include_router(common.router, dependencies=_auth)


@app.get("/api/health")
def health():
    return {"ok": True, "app": "enroute", "version": app.version}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=True)
