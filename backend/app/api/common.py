"""通用任务查询 + 数据导出/导入。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Analysis, Place, RideOrder
from ..schemas import ImportIn
from ..services import config_service
from ..services import jobs as jobs_svc

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs_svc.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return jobs_svc.job_view(job)


@router.get("/data/export")
def export_data(include_keys: bool = False, db: Session = Depends(get_db)):
    data: dict = {
        "version": 1,
        "exported_at": None,
        "places": [
            {"id": p.id, "name": p.name, "address": p.address, "notes": p.notes, "lng": p.lng, "lat": p.lat}
            for p in db.scalars(select(Place).order_by(Place.id))
        ],
        "orders": [
            {
                "id": o.id, "name": o.name,
                "pickup_name": o.pickup_name, "pickup_lng": o.pickup_lng, "pickup_lat": o.pickup_lat,
                "dropoff_name": o.dropoff_name, "dropoff_lng": o.dropoff_lng, "dropoff_lat": o.dropoff_lat,
                "mode": o.mode, "revenue": o.revenue, "toll_option": o.toll_option,
                "deadline": o.deadline, "notes": o.notes,
            }
            for o in db.scalars(select(RideOrder).order_by(RideOrder.id))
        ],
        "settings": config_service.get_settings(db),
        "defaults": config_service.get_defaults(db),
    }
    if include_keys:
        data["providers"] = config_service.get_providers_cfg(db)
    import datetime as _dt

    data["exported_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
    return data


@router.post("/data/import")
def import_data(body: ImportIn, db: Session = Depends(get_db)):
    data = body.data or {}
    if body.mode == "replace":
        for row in db.scalars(select(Place)):
            db.delete(row)
        for row in db.scalars(select(RideOrder)):
            db.delete(row)

    def upsert_place(p: dict):
        pid = p.get("id")
        row = db.get(Place, pid) if pid and body.mode == "merge" else None
        if row is None:
            row = Place()
            db.add(row)
        row.name = p.get("name") or "未命名"
        row.address = p.get("address") or ""
        row.notes = p.get("notes") or ""
        row.lng = p.get("lng")
        row.lat = p.get("lat")

    def upsert_order(o: dict):
        oid = o.get("id")
        row = db.get(RideOrder, oid) if oid and body.mode == "merge" else None
        if row is None:
            row = RideOrder()
            db.add(row)
        for k in ("name", "pickup_name", "pickup_lng", "pickup_lat", "dropoff_name",
                  "dropoff_lng", "dropoff_lat", "mode", "revenue", "toll_option", "deadline", "notes"):
            if k in o:
                setattr(row, k, o[k])

    for p in data.get("places") or []:
        upsert_place(p)
    for o in data.get("orders") or []:
        upsert_order(o)
    if data.get("settings"):
        config_service.save_settings(db, data["settings"])
    if data.get("defaults"):
        config_service.save_defaults(db, data["defaults"])
    if data.get("providers"):
        config_service.save_providers_cfg(db, data["providers"])
    db.commit()

    counts = {
        "places": db.query(Place).count(),
        "orders": db.query(RideOrder).count(),
        "analyses": db.query(Analysis).count(),
    }
    return {"ok": True, "counts": counts}
