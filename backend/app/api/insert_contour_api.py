"""插入点代价等值线：任务发起、历史列表、详情、删除、显式重算。

结果持久化在 insert_contours 表，按参数指纹去重：相同用户/起终点/策略/采样密度/
走廊宽度/出发时段/避让条件再次分析时直接命中缓存，零 API 成本。按用户隔离。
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
from ..models import InsertContour, User
from ..schemas import InsertContourJobIn, PointIn, RecontourIn
from ..services import config_service, insert_contour
from ..services import jobs as jobs_svc
from ..services.providers import factory
from ..services.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["insert-contour"])

POLICY_LABELS = {"time": "时间优先", "distance": "路程优先", "cost": "成本优先"}


def _pt(p) -> dict | None:
    if p is None or p.lng is None or p.lat is None:
        return None
    return {"name": p.name or "", "lng": p.lng, "lat": p.lat}


def _own(db: Session, user: User, contour_id: int) -> InsertContour:
    row = db.get(InsertContour, contour_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="分析不存在")
    return row


def _fingerprint(
    user_id: int,
    provider_id: str,
    origin: dict,
    dest: dict,
    body: InsertContourJobIn,
) -> str:
    depart_slot = "realtime" if not body.depart_at else body.depart_at[:13]  # 截到小时
    raw = json.dumps({
        "user": user_id,
        "provider": provider_id,
        "origin": [round(origin["lng"], 5), round(origin["lat"], 5)],
        "dest": [round(dest["lng"], 5), round(dest["lat"], 5)],
        "policy": body.policy,
        "resolution": body.resolution,
        "corridor_ratio": body.corridor_ratio,
        "margin_ratio": body.margin_ratio,
        "depart_slot": depart_slot,
        "avoid": {"tolls": body.avoid.tolls, "ferry": body.avoid.ferry, "highway": body.avoid.highway},
    }, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()


def _summary(row: InsertContour) -> dict:
    return {
        "id": row.id,
        "label": row.label,
        "origin_name": row.origin_name,
        "origin_lng": row.origin_lng,
        "origin_lat": row.origin_lat,
        "dest_name": row.dest_name,
        "dest_lng": row.dest_lng,
        "dest_lat": row.dest_lat,
        "provider": row.provider,
        "params": row.params,
        "ok_rate": (row.result or {}).get("ok_rate"),
        "duration_ms": row.duration_ms,
        "computed_at": row.computed_at.isoformat() if row.computed_at else None,
    }


def _params_for_store(body: InsertContourJobIn, result: dict) -> dict:
    return {
        "policy": body.policy,
        "resolution": body.resolution,
        "corridor_ratio": body.corridor_ratio,
        "margin_ratio": body.margin_ratio,
        "depart_at": body.depart_at,
        "depart_slot": "realtime" if not body.depart_at else body.depart_at[:13],
        "avoid": {"tolls": body.avoid.tolls, "ferry": body.avoid.ferry, "highway": body.avoid.highway},
        "grid_rows": result["params"]["grid_rows"],
        "grid_cols": result["params"]["grid_cols"],
        "sample_count": result["params"]["sample_count"],
    }


async def _compute_and_save(
    user_id: int,
    provider,
    body: InsertContourJobIn,
    origin: dict,
    dest: dict,
    fingerprint: str,
    job,
) -> dict:
    started = _dt.datetime.now()
    with SessionLocal() as job_db:
        settings = config_service.get_settings(job_db, job_db.get(User, user_id))

        def progress(p):
            job.progress = p

        result = await insert_contour.run_insert_contour(
            provider, job_db, origin, dest, body.depart_at, settings,
            policy=body.policy,
            resolution=body.resolution,
            corridor_ratio=body.corridor_ratio,
            margin_ratio=body.margin_ratio,
            avoid_tolls=body.avoid.tolls,
            avoid_ferry=body.avoid.ferry,
            avoid_highway=body.avoid.highway,
            progress_cb=progress,
        )

    depart_slot = "realtime" if not body.depart_at else body.depart_at[:13]
    label = f"{origin.get('name') or '起点'}→{dest.get('name') or '终点'} · {POLICY_LABELS.get(body.policy, body.policy)} · {depart_slot}"
    duration_ms = int((_dt.datetime.now() - started).total_seconds() * 1000)

    with SessionLocal() as save_db:
        row = save_db.scalars(select(InsertContour).where(InsertContour.fingerprint == fingerprint)).first()
        if row is None:
            row = InsertContour(user_id=user_id, fingerprint=fingerprint)
            save_db.add(row)
        row.label = label
        row.origin_name = origin.get("name") or "起点"
        row.origin_lng = origin["lng"]
        row.origin_lat = origin["lat"]
        row.dest_name = dest.get("name") or "终点"
        row.dest_lng = dest["lng"]
        row.dest_lat = dest["lat"]
        row.provider = provider.id
        row.params = _params_for_store(body, result)
        row.result = result
        row.duration_ms = duration_ms
        row.computed_at = _dt.datetime.now(_dt.timezone.utc)
        save_db.commit()
        save_db.refresh(row)
        return {"contour_id": row.id}


@router.post("/insert/contour/jobs")
async def start_insert_contour(body: InsertContourJobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    origin = _pt(body.origin)
    dest = _pt(body.dest)
    if not origin or not dest:
        raise HTTPException(status_code=400, detail="行程起终点坐标缺失")

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    fp = _fingerprint(user.id, provider.id, origin, dest, body)
    existing = db.scalars(select(InsertContour).where(InsertContour.fingerprint == fp)).first()
    if existing is not None and not body.force:
        return {"cached": True, "contour_id": existing.id, "job_id": None}

    job = jobs_svc.create_job("insert-contour", owner_id=user.id)
    jobs_svc.start(job, _compute_and_save(user.id, provider, body, origin, dest, fp, job))
    return {"cached": False, "contour_id": None, "job_id": job.id}


@router.get("/insert-contours")
def list_insert_contours(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(InsertContour).where(InsertContour.user_id == user.id).order_by(InsertContour.computed_at.desc()))
    return [_summary(r) for r in rows]


@router.get("/insert-contours/{contour_id}")
def get_insert_contour(contour_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _own(db, user, contour_id)
    return {**_summary(row), "result": row.result}


@router.post("/insert-contours/{contour_id}/recontour")
def recontour_insert_contour(contour_id: int, body: RecontourIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """仅调整等值线阈值：从已存网格重绘，零 API 成本。"""
    row = _own(db, user, contour_id)
    if not row.result:
        raise HTTPException(status_code=404, detail="分析不存在")
    result = row.result
    if not (result.get("grid") or {}).get("delta"):
        raise HTTPException(status_code=400, detail="该分析缺少网格数据，请显式重算")
    levels_map = {
        "time": body.time_levels,
        "distance": body.distance_levels,
        "cost": body.cost_levels,
    }
    insert_contour.rebuild_contours(result, levels_map)
    row.params = {**row.params, "levels": result["params"]["levels"]}
    row.result = result
    flag_modified(row, "result")  # 原地修改 JSON 列，需显式标脏才会写库
    db.commit()
    return {**_summary(row), "result": result}


@router.delete("/insert-contours/{contour_id}")
def delete_insert_contour(contour_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _own(db, user, contour_id)
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/insert-contours/{contour_id}/recompute")
async def recompute_insert_contour(contour_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """显式重算：绕过缓存重新采样。"""
    row = _own(db, user, contour_id)

    cfg = config_service.get_providers_cfg(db)
    provider = factory.create(row.provider, cfg)
    if not provider.ready and row.provider != "mock":
        provider = factory.resolve(None, cfg)

    origin = {"name": row.origin_name, "lng": row.origin_lng, "lat": row.origin_lat}
    dest = {"name": row.dest_name, "lng": row.dest_lng, "lat": row.dest_lat}
    p = row.params or {}
    avoid = p.get("avoid") or {}
    body = InsertContourJobIn(
        origin=PointIn(**origin),
        dest=PointIn(**dest),
        depart_at=p.get("depart_at"),
        policy=p.get("policy", "time"),
        resolution=p.get("resolution", "medium"),
        corridor_ratio=p.get("corridor_ratio"),
        margin_ratio=p.get("margin_ratio"),
        avoid={
            "tolls": bool(avoid.get("tolls")),
            "ferry": bool(avoid.get("ferry")),
            "highway": bool(avoid.get("highway")),
        },
        force=True,
    )
    fp = _fingerprint(user.id, provider.id, origin, dest, body)
    job = jobs_svc.create_job("insert-contour", owner_id=user.id)
    jobs_svc.start(job, _compute_and_save(user.id, provider, body, origin, dest, fp, job))
    return {"job_id": job.id}
