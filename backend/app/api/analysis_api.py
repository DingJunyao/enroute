"""可达性分析：任务发起、历史列表、详情、显式重算、重绘等值线、点查询。

结果持久化在 analyses 表（按参数指纹去重）；指纹包含 用户/采样半径/策略/出发时段/
服务商，不含等值线阈值（阈值变化走 /recontour 零成本重绘）。分析按用户隔离。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..db import SessionLocal, get_db
from ..deps import get_current_user
from ..models import Analysis, User
from ..schemas import AnalysisJobIn, PointIn, RecontourIn
from ..services import config_service, isochrone
from ..services import jobs as jobs_svc
from ..services import routing_service
from ..services.providers import factory
from ..services.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["analysis"])

POLICY_LABELS = {"time": "时间优先", "distance": "路程优先", "cost": "成本优先"}


def _fingerprint(user_id: int, provider_id: str, origin: tuple[float, float], body: AnalysisJobIn) -> str:
    depart_slot = "realtime" if not body.depart_at else body.depart_at[:13]  # 截到小时
    raw = json.dumps({
        "user": user_id,
        "provider": provider_id,
        "origin": [round(origin[0], 5), round(origin[1], 5)],
        "policy": body.policy,
        "radii_km": body.radii_km or isochrone.DEFAULT_RADII_KM,
        "depart_slot": depart_slot,
        "focus": [[round(fp.lng, 5), round(fp.lat, 5)] for fp in (body.focus_points or [])],
    }, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()


def _summary(a: Analysis) -> dict:
    return {
        "id": a.id,
        "label": a.label,
        "origin_name": a.origin_name,
        "origin_lng": a.origin_lng,
        "origin_lat": a.origin_lat,
        "provider": a.provider,
        "params": a.params,
        "ok_rate": (a.result or {}).get("ok_rate"),
        "duration_ms": a.duration_ms,
        "computed_at": a.computed_at.isoformat() if a.computed_at else None,
    }


def _own(db: Session, user: User, analysis_id: int) -> Analysis:
    a = db.get(Analysis, analysis_id)
    if a is None or a.user_id != user.id:
        raise HTTPException(status_code=404, detail="分析不存在")
    return a


@router.post("/analysis/jobs")
async def start_analysis(body: AnalysisJobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.origin.lng is None:
        raise HTTPException(status_code=400, detail="起点坐标缺失")
    origin = (body.origin.lng, body.origin.lat)

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    fp = _fingerprint(user.id, provider.id, origin, body)
    existing = db.scalars(select(Analysis).where(Analysis.fingerprint == fp)).first()
    if existing is not None and not body.force:
        return {"cached": True, "analysis_id": existing.id, "job_id": None}

    async def _run():
        started = _dt.datetime.now()
        with SessionLocal() as job_db:
            settings = config_service.get_settings(job_db, job_db.get(User, user.id))
            route_fn = routing_service.make_route_fn(provider, job_db, body.depart_at, settings)

            def progress(p):
                job.progress = p

            result = await isochrone.run_isochrone(provider, origin, body.model_dump(exclude={"origin", "provider", "force"}), settings, route_fn, progress)

        depart_slot = "realtime" if not body.depart_at else body.depart_at[:13]
        label = body.label or f"{body.origin.name or '起点'} · {POLICY_LABELS.get(body.policy, body.policy)} · {depart_slot}"
        duration_ms = int((_dt.datetime.now() - started).total_seconds() * 1000)
        with SessionLocal() as save_db:
            row = save_db.scalars(select(Analysis).where(Analysis.fingerprint == fp)).first()
            if row is None:
                row = Analysis(user_id=user.id, fingerprint=fp)
                save_db.add(row)
            row.label = label
            row.origin_name = body.origin.name or "起点"
            row.origin_lng = origin[0]
            row.origin_lat = origin[1]
            row.provider = provider.id
            row.params = {
                "policy": body.policy,
                "radii_km": body.radii_km or isochrone.DEFAULT_RADII_KM,
                "depart_slot": depart_slot,
                "depart_at": body.depart_at,
                "levels": result["params"]["levels"],
                "focus_points": [fp.model_dump() for fp in (body.focus_points or [])],
            }
            row.result = result
            row.duration_ms = duration_ms
            row.computed_at = _dt.datetime.now(_dt.timezone.utc)
            save_db.commit()
            save_db.refresh(row)
            return {"analysis_id": row.id}

    job = jobs_svc.create_job("analysis", owner_id=user.id)
    jobs_svc.start(job, _run())
    return {"cached": False, "job_id": job.id, "analysis_id": None}


@router.get("/analyses")
def list_analyses(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Analysis).where(Analysis.user_id == user.id).order_by(Analysis.computed_at.desc()))
    return [_summary(a) for a in rows]


@router.get("/analyses/{analysis_id}")
def get_analysis(analysis_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = _own(db, user, analysis_id)
    return {**_summary(a), "result": a.result}


@router.delete("/analyses/{analysis_id}")
def delete_analysis(analysis_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = _own(db, user, analysis_id)
    db.delete(a)
    db.commit()
    return {"ok": True}


@router.post("/analyses/{analysis_id}/recompute")
async def recompute_analysis(analysis_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """显式重算：绕过缓存重新采样。"""
    a = _own(db, user, analysis_id)

    cfg = config_service.get_providers_cfg(db)
    provider = factory.create(a.provider, cfg)
    if not provider.ready and a.provider != "mock":
        provider = factory.resolve(None, cfg)

    origin = (a.origin_lng, a.origin_lat)
    body = AnalysisJobIn(
        origin=PointIn(name=a.origin_name, lng=origin[0], lat=origin[1]),
        label=a.label,
        policy=a.params.get("policy", "time"),
        depart_at=a.params.get("depart_at"),
        radii_km=a.params.get("radii_km"),
        time_levels=a.params.get("levels", {}).get("time"),
        distance_levels=a.params.get("levels", {}).get("distance"),
        cost_levels=a.params.get("levels", {}).get("cost"),
        focus_points=a.params.get("focus_points"),
        force=True,
    )

    async def _run():
        with SessionLocal() as job_db:
            settings = config_service.get_settings(job_db, job_db.get(User, user.id))
            route_fn = routing_service.make_route_fn(provider, job_db, body.depart_at, settings, force=True)

            def progress(p):
                job.progress = p

            result = await isochrone.run_isochrone(provider, origin, body.model_dump(exclude={"origin", "provider", "force"}), settings, route_fn, progress)

        with SessionLocal() as save_db:
            row = save_db.get(Analysis, analysis_id)
            if row:
                row.result = result
                row.provider = provider.id
                row.params = {**row.params, "levels": result["params"]["levels"]}
                row.computed_at = _dt.datetime.now(_dt.timezone.utc)
                save_db.commit()
                return {"analysis_id": row.id}
        return {"analysis_id": analysis_id}

    job = jobs_svc.create_job("analysis", owner_id=user.id)
    jobs_svc.start(job, _run())
    return {"cached": False, "job_id": job.id}


@router.post("/analyses/{analysis_id}/recontour")
def recontour_analysis(analysis_id: int, body: RecontourIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """仅调整等值线阈值：从已存网格重绘，零 API 成本。"""
    a = _own(db, user, analysis_id)
    if not a.result:
        raise HTTPException(status_code=404, detail="分析不存在")
    result = a.result
    for key, levels in (("time", body.time_levels), ("distance", body.distance_levels), ("cost", body.cost_levels)):
        if levels:
            result["params"]["levels"][key] = [float(x) for x in levels]
    if not result.get("samples"):
        raise HTTPException(status_code=400, detail="该分析缺少采样数据，请显式重算")
    # 由已存采样重建网格与等值线：顺带升级网格分辨率，零 API 成本
    isochrone.rebuild_from_samples(result)
    a.params = {**a.params, "levels": result["params"]["levels"]}
    a.result = result
    flag_modified(a, "result")  # 原地修改 JSON 列，需显式标脏才会写库
    db.commit()
    return {**_summary(a), "result": result}


@router.get("/analyses/{analysis_id}/query")
def query_analysis_point(analysis_id: int, lng: float, lat: float, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = _own(db, user, analysis_id)
    if not a.result:
        raise HTTPException(status_code=404, detail="分析不存在")
    return isochrone.query_point((a.origin_lng, a.origin_lat), a.result, lng, lat)
