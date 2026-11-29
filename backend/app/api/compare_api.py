"""订单对比与插入行程（任务式）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..deps import get_current_user
from ..models import RideOrder, User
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
async def start_compare(body: CompareJobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    origin = _pt(body.origin)
    dest = _pt(body.dest)
    if not origin or not dest:
        raise HTTPException(status_code=400, detail="原计划行程起终点坐标缺失")
    orders = []
    for oid in body.order_ids:
        o = db.get(RideOrder, oid)
        if o is None or o.user_id != user.id:
            continue  # 不存在或不属于当前用户，跳过
        orders.append({
            "id": o.id, "name": o.name, "mode": o.mode,
            "revenue": o.revenue, "toll_option": o.toll_option, "deadline": o.deadline,
            "pickup": {"name": o.pickup_name, "lng": o.pickup_lng, "lat": o.pickup_lat},
            "dropoff": {"name": o.dropoff_name, "lng": o.dropoff_lng, "lat": o.dropoff_lat},
            # auto：按高速费承担方式决定；也允许前端按单手动覆盖
            "policy": body.order_policies.get(str(o.id), "auto"),
        })
    if not orders:
        raise HTTPException(status_code=400, detail="没有可对比的订单")

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    settings = config_service.get_settings(db, user)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    async def _run():
        with SessionLocal() as job_db:
            job_settings = config_service.get_settings(job_db, job_db.get(User, user.id))

            def progress(p):
                job.progress = p

            result = await compare.run_compare(
                provider, job_db, origin, dest, body.depart_at, orders, job_settings, progress,
                provider, job_db, origin, dest, body.depart_at, orders, settings, progress,
                baseline_policy=body.baseline_policy,
                pickup_leg_policy=body.pickup_leg_policy,
                final_leg_policy=body.final_leg_policy,
                avoid_tolls=body.avoid.tolls,
                avoid_ferry=body.avoid.ferry,
                avoid_highway=body.avoid.highway,
            )

        # 按所选优先级排序并标记最优（不可行单排后，有截止风险的排后）
        results = result["results"]
        key_map = {
            "net": lambda r: (
                r.get("feasible", False),
                not r.get("deadline_risk", False),
                r.get("net_yuan", -9999),
            ),
            "extra_time": lambda r: (
                r.get("feasible", False),
                not r.get("deadline_risk", False),
                -r.get("extra_duration_s", 10**9),
            ),
            "extra_distance": lambda r: (
                r.get("feasible", False),
                not r.get("deadline_risk", False),
                -r.get("extra_distance_m", 10**9),
            ),
        }
        results.sort(key=key_map[body.priority], reverse=True)
        result["priority"] = body.priority
        # 只在可行订单里推荐；全部来不及时不硬推第一名
        top = results[0] if results else None
        result["best_id"] = (
            top.get("id")
            if top and not top.get("error") and top.get("feasible", False)
            else None
        )
        return result

    job = jobs_svc.create_job("compare", owner_id=user.id)
    jobs_svc.start(job, _run())
    return {"job_id": job.id}


@router.post("/insert/jobs")
async def start_insert(body: InsertJobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    origin = _pt(body.origin)
    dest = _pt(body.dest)
    if not origin or not dest:
        raise HTTPException(status_code=400, detail="行程起终点坐标缺失")
    waypoints = [w for w in (_pt(w) for w in body.waypoints) if w]
    if not waypoints:
        raise HTTPException(status_code=400, detail="至少需要一个插入点")
    if len(waypoints) > 2:
        waypoints = waypoints[:2]
    if body.segment_policies is not None and len(body.segment_policies) != len(waypoints) + 1:
        raise HTTPException(
            status_code=400,
            detail=f"分段策略数量应为 {len(waypoints) + 1}（与路段数一致）",
        )

    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    settings = config_service.get_settings(db, user)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    async def _run():
        with SessionLocal() as job_db:
            return await compare.run_insert(
                provider, job_db, origin, dest, body.depart_at, waypoints, settings,
                policy=body.policy, segment_policies=body.segment_policies,
                avoid_tolls=body.avoid.tolls,
                avoid_ferry=body.avoid.ferry,
                avoid_highway=body.avoid.highway,
            )

    job = jobs_svc.create_job("insert", owner_id=user.id)
    jobs_svc.start(job, _run())
    return {"job_id": job.id}
