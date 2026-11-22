"""订单对比与插入行程（任务式）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..models import RideOrder
from ..schemas import CompareJobIn, InsertJobIn
from ..services import compare, config_service
from ..services import jobs as jobs_svc
from ..services.providers import factory
from ..services.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["compare"])


def _pt(p) -> dict | None:
    if p is None or p.lng is None or p.lat is None:
        return None
    return {"name": p.name or "", "lng": p.lng, "lat": p.lat}


@router.post("/compare/jobs")
async def start_compare(body: CompareJobIn, db: Session = Depends(get_db)):
    origin = _pt(body.origin)
    dest = _pt(body.dest)
    if not origin or not dest:
        raise HTTPException(status_code=400, detail="原计划行程起终点坐标缺失")
    orders = []
    for oid in body.order_ids:
        o = db.get(RideOrder, oid)
        if o is None:
            continue
        orders.append({
            "id": o.id, "name": o.name, "mode": o.mode,
            "revenue": o.revenue, "toll_option": o.toll_option, "deadline": o.deadline,
            "pickup": {"name": o.pickup_name, "lng": o.pickup_lng, "lat": o.pickup_lat},
            "dropoff": {"name": o.dropoff_name, "lng": o.dropoff_lng, "lat": o.dropoff_lat},
        })
    if not orders:
        raise HTTPException(status_code=400, detail="没有可对比的订单")

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    settings = config_service.get_settings(db)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    async def _run():
        with SessionLocal() as job_db:
            def progress(p):
                job.progress = p

            result = await compare.run_compare(provider, job_db, origin, dest, body.depart_at, orders, settings, progress)

        # 按所选优先级排序并标记最优（不可行单排后）
        results = result["results"]
        key_map = {
            "net": lambda r: (r.get("feasible", False), r.get("net_yuan", -9999)),
            "extra_time": lambda r: (r.get("feasible", False), -r.get("extra_duration_s", 10**9)),
            "extra_distance": lambda r: (r.get("feasible", False), -r.get("extra_distance_m", 10**9)),
        }
        results.sort(key=key_map[body.priority], reverse=True)
        result["priority"] = body.priority
        result["best_id"] = results[0].get("id") if results and not results[0].get("error") else None
        return result

    job = jobs_svc.create_job("compare")
    jobs_svc.start(job, _run())
    return {"job_id": job.id}


@router.post("/insert/jobs")
async def start_insert(body: InsertJobIn, db: Session = Depends(get_db)):
    origin = _pt(body.origin)
    dest = _pt(body.dest)
    if not origin or not dest:
        raise HTTPException(status_code=400, detail="行程起终点坐标缺失")
    waypoints = [w for w in (_pt(w) for w in body.waypoints) if w]
    if not waypoints:
        raise HTTPException(status_code=400, detail="至少需要一个插入点")
    if len(waypoints) > 2:
        waypoints = waypoints[:2]

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    settings = config_service.get_settings(db)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    async def _run():
        with SessionLocal() as job_db:
            return await compare.run_insert(provider, job_db, origin, dest, body.depart_at, waypoints, settings)

    job = jobs_svc.create_job("insert")
    jobs_svc.start(job, _run())
    return {"job_id": job.id}
