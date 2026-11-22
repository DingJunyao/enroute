"""配置与自检：GET/PUT /api/config、GET/PUT /api/settings、POST /api/providers/test。"""
from __future__ import annotations

import datetime as _dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..schemas import ConfigPatchIn, ProviderTestIn, SettingsPatchIn
from ..services import config_service, time_model
from ..services.providers import factory
from ..services.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["config"])

# 自检样例：天安门 → 北京站（GCJ02）
_TEST_ORIGIN = (116.397428, 39.909230)
_TEST_DEST = (116.427400, 39.903000)


def _provider_view(cfg: dict) -> dict:
    """单个服务商的 key 掩码视图 + 就绪状态。"""
    out = {}
    for pid in config_service.PROVIDER_IDS:
        fields = cfg.get(pid) or {}
        view = {k: config_service.mask(v) for k, v in fields.items()}
        p = factory.create(pid, cfg)
        view["ws_ready"] = p.ready
        view["jsapi_ready"] = all(fields.get(f) for f in p.jsapi_fields) if p.jsapi_fields else False
        view["meta"] = p.meta()
        out[pid] = view
    return out


@router.get("/config")
def get_config(db: Session = Depends(get_db)):
    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    settings = config_service.get_settings(db)

    try:
        resolved = factory.resolve(defaults.get("routing_provider"), cfg)
        effective = {"routing_provider": resolved.id, "is_demo": resolved.id == "mock"}
    except ProviderError as exc:
        effective = {"routing_provider": None, "is_demo": True, "error": str(exc)}

    return {
        "providers": _provider_view(cfg),
        "defaults": defaults,
        "settings": settings,
        "effective": effective,
        "time_model": time_model.factors_summary(settings),
    }


@router.put("/config")
def put_config(body: ConfigPatchIn, db: Session = Depends(get_db)):
    if body.providers is not None:
        config_service.save_providers_cfg(db, body.providers)
    if body.defaults is not None:
        config_service.save_defaults(db, body.defaults)
    return get_config(db)


@router.get("/settings")
def get_settings_api(db: Session = Depends(get_db)):
    return {
        "settings": config_service.get_settings(db),
        "time_model": time_model.factors_summary(config_service.get_settings(db)),
    }


@router.put("/settings")
def put_settings_api(body: SettingsPatchIn, db: Session = Depends(get_db)):
    saved = config_service.save_settings(db, body.settings)
    return {
        "settings": saved,
        "time_model": time_model.factors_summary(saved),
    }


@router.post("/providers/test")
async def test_provider(body: ProviderTestIn, db: Session = Depends(get_db)):
    """用样例路线自检服务商凭据与配额。"""
    cfg = config_service.get_providers_cfg(db)
    try:
        p = factory.create(body.provider, cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not p.ready:
        return {"ok": False, "message": f"未配置 {p.label} 的 Web 服务凭据"}
    started = _dt.datetime.now()
    try:
        res = await p.route(_TEST_ORIGIN, _TEST_DEST)
    except ProviderError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"调用失败: {exc}"}
    return {
        "ok": True,
        "message": f"{p.label} 连接正常",
        "sample": {
            "distance_m": res.get("distance_m"),
            "duration_s": res.get("duration_s"),
            "toll_yuan": res.get("toll_yuan"),
        },
        "elapsed_ms": int((_dt.datetime.now() - started).total_seconds() * 1000),
    }
