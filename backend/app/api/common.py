"""通用任务查询 + 数据导出/导入。数据按登录用户隔离，凭据与默认项为全局。"""
from __future__ import annotations

import datetime as _dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import Analysis, InsertContour, Place, RideOrder, User
from ..schemas import ImportIn
from ..services import config_service
from ..services import jobs as jobs_svc

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/jobs/{job_id}")
def get_job(job_id: str, user: User = Depends(get_current_user)):
    job = jobs_svc.get(job_id)
    if job is None or (job.owner_id and job.owner_id != user.id and not user.is_admin):
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return jobs_svc.job_view(job)


@router.get("/data/export")
def export_data(include_keys: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """导出当前用户的地点/订单/分析/设置。服务商凭据是全局配置，仅管理员可导出。"""
    if include_keys and not user.is_admin:
        raise HTTPException(status_code=403, detail="仅管理员可导出服务商凭据")
    data: dict = {
        "version": 2,
        "exported_at": None,
        "places": [
            {"id": p.id, "name": p.name, "address": p.address, "notes": p.notes, "lng": p.lng, "lat": p.lat}
            for p in db.scalars(select(Place).where(Place.user_id == user.id).order_by(Place.id))
        ],
        "orders": [
            {
                "id": o.id, "name": o.name,
                "pickup_name": o.pickup_name, "pickup_lng": o.pickup_lng, "pickup_lat": o.pickup_lat,
                "dropoff_name": o.dropoff_name, "dropoff_lng": o.dropoff_lng, "dropoff_lat": o.dropoff_lat,
                "mode": o.mode, "revenue": o.revenue, "toll_option": o.toll_option,
                "deadline": o.deadline, "notes": o.notes,
            }
            for o in db.scalars(select(RideOrder).where(RideOrder.user_id == user.id).order_by(RideOrder.id))
        ],
        "analyses": [
            {
                "fingerprint": a.fingerprint, "label": a.label,
                "origin_name": a.origin_name, "origin_lng": a.origin_lng, "origin_lat": a.origin_lat,
                "provider": a.provider, "params": a.params, "result": a.result,
                "duration_ms": a.duration_ms,
                "computed_at": a.computed_at.isoformat() if a.computed_at else None,
            }
            for a in db.scalars(select(Analysis).where(Analysis.user_id == user.id).order_by(Analysis.id))
        ],
        "insert_contours": [
            {
                "fingerprint": c.fingerprint, "label": c.label,
                "origin_name": c.origin_name, "origin_lng": c.origin_lng, "origin_lat": c.origin_lat,
                "dest_name": c.dest_name, "dest_lng": c.dest_lng, "dest_lat": c.dest_lat,
                "provider": c.provider, "params": c.params, "result": c.result,
                "duration_ms": c.duration_ms,
                "computed_at": c.computed_at.isoformat() if c.computed_at else None,
            }
            for c in db.scalars(select(InsertContour).where(InsertContour.user_id == user.id).order_by(InsertContour.id))
        ],
        "settings": config_service.get_settings(db, user),
        "defaults": config_service.get_defaults(db),
    }
    if include_keys:
        data["providers"] = config_service.get_providers_cfg(db)

    data["exported_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
    return data


@router.post("/data/import")
def import_data(body: ImportIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """合并模式按 id/指纹 upsert 到当前用户名下；替换模式先清空当前用户的同类型数据。

    providers/defaults 是全局配置：仅管理员导入时生效，普通用户导入自动跳过。
    """
    data = body.data or {}
    if body.mode == "replace":
        for model in (Place, RideOrder, Analysis, InsertContour):
            for row in db.scalars(select(model).where(model.user_id == user.id)):
                db.delete(row)

    def upsert_place(p: dict):
        pid = p.get("id")
        row = db.get(Place, pid) if pid and body.mode == "merge" else None
        if row is None or row.user_id != user.id:
            row = Place(user_id=user.id)
            db.add(row)
        row.name = p.get("name") or "未命名"
        row.address = p.get("address") or ""
        row.notes = p.get("notes") or ""
        row.lng = p.get("lng")
        row.lat = p.get("lat")

    def upsert_order(o: dict):
        oid = o.get("id")
        row = db.get(RideOrder, oid) if oid and body.mode == "merge" else None
        if row is None or row.user_id != user.id:
            row = RideOrder(user_id=user.id)
            db.add(row)
        for k in ("name", "pickup_name", "pickup_lng", "pickup_lat", "dropoff_name",
                  "dropoff_lng", "dropoff_lat", "mode", "revenue", "toll_option", "deadline", "notes"):
            if k in o:
                setattr(row, k, o[k])

    def upsert_analysis(a: dict):
        fp = a.get("fingerprint") or ""
        row = db.scalars(select(Analysis).where(
            Analysis.user_id == user.id, Analysis.fingerprint == fp)).first() if body.mode == "merge" else None
        if row is None:
            row = Analysis(user_id=user.id, fingerprint=fp)
            db.add(row)
        for k in ("label", "origin_name", "origin_lng", "origin_lat", "provider",
                  "params", "result", "duration_ms"):
            if k in a:
                setattr(row, k, a[k])
        row.computed_at = _dt.datetime.now(_dt.timezone.utc)

    def upsert_contour(c: dict):
        fp = c.get("fingerprint") or ""
        row = db.scalars(select(InsertContour).where(
            InsertContour.user_id == user.id, InsertContour.fingerprint == fp)).first() if body.mode == "merge" else None
        if row is None:
            row = InsertContour(user_id=user.id, fingerprint=fp)
            db.add(row)
        for k in ("label", "origin_name", "origin_lng", "origin_lat", "dest_name", "dest_lng",
                  "dest_lat", "provider", "params", "result", "duration_ms"):
            if k in c:
                setattr(row, k, c[k])
        row.computed_at = _dt.datetime.now(_dt.timezone.utc)

    for p in data.get("places") or []:
        upsert_place(p)
    for o in data.get("orders") or []:
        upsert_order(o)
    for a in data.get("analyses") or []:
        upsert_analysis(a)
    for c in data.get("insert_contours") or []:
        upsert_contour(c)
    if data.get("settings"):
        config_service.save_settings(db, user, data["settings"])
    if data.get("defaults") and user.is_admin:
        config_service.save_defaults(db, data["defaults"])
    if data.get("providers") and user.is_admin:
        config_service.save_providers_cfg(db, data["providers"])
    db.commit()

    counts = {
        "places": db.query(Place).filter(Place.user_id == user.id).count(),
        "orders": db.query(RideOrder).filter(RideOrder.user_id == user.id).count(),
        "analyses": db.query(Analysis).filter(Analysis.user_id == user.id).count(),
        "insert_contours": db.query(InsertContour).filter(InsertContour.user_id == user.id).count(),
    }
    return {"ok": True, "counts": counts}
