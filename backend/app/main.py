"""顺路罗盘 EnRoute 后端入口。"""
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config
from .db import init_db
from .services.providers.base import ProviderError
from .api import analysis_api, common, compare_api, config_api, orders_api, places_api, routing_api

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="顺路罗盘 EnRoute", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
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


app.include_router(config_api.router)
app.include_router(places_api.router)
app.include_router(orders_api.router)
app.include_router(routing_api.router)
app.include_router(analysis_api.router)
app.include_router(compare_api.router)
app.include_router(common.router)


@app.get("/api/health")
def health():
    return {"ok": True, "app": "enroute", "version": app.version}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=True)
