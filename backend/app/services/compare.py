"""订单对比与插入行程编排。

时间线处理：接单后三段腿按顺序推算各段出发时刻再缩放耗时（比统一用同一
出发时刻更贴近实际接客 ETA）。
"""
from __future__ import annotations

import asyncio
import datetime as _dt

from sqlalchemy.orm import Session

from . import cost as cost_svc
from . import time_model
from .routing_service import route_scaled
from .providers.base import BaseProvider


def _depart_dt(depart_at: str | None) -> _dt.datetime:
    if not depart_at:
        return _dt.datetime.now()
    try:
        return _dt.datetime.fromisoformat(depart_at.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return _dt.datetime.now()


def _deadline_dt(depart: _dt.datetime, deadline: str | None) -> _dt.datetime | None:
    if not deadline or ":" not in deadline:
        return None
    try:
        hh, mm = deadline.split(":")[:2]
        return depart.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    except (ValueError, TypeError):
        return None


async def run_compare(
    provider: BaseProvider,
    db: Session,
    origin: dict,
    dest: dict,
    depart_at: str | None,
    orders: list[dict],
    settings: dict | None,
    progress_cb=None,
) -> dict:
    """对比多个候选订单。

    origin/dest: {name, lng, lat}; orders: [{id, name, pickup{lng,lat,name}, dropoff{...},
    mode, revenue, toll_option, deadline}]，坐标缺失的订单直接标记不可用。
    """
    o = (origin["lng"], origin["lat"])
    d = (dest["lng"], dest["lat"])
    depart = _depart_dt(depart_at)
    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))

    baseline = await route_scaled(provider, o, d, depart_at=depart_at, settings=settings, db=db, limiter=limiter)

    total_units = 1 + len(orders) * 3
    done_units = 1

    def tick():
        nonlocal done_units
        done_units += 1
        if progress_cb:
            progress_cb(done_units / total_units)

    results: list[dict] = []

    async def _one(order: dict) -> dict:
        nonlocal done_units
        pickup = order.get("pickup") or {}
        dropoff = order.get("dropoff") or {}
        if not pickup.get("lng") or not dropoff.get("lng"):
            done_units += 3
            if progress_cb:
                progress_cb(done_units / total_units)
            return {**order, "error": "缺少上车点或下车点坐标", "feasible": False}

        p = (pickup["lng"], pickup["lat"])
        q = (dropoff["lng"], dropoff["lat"])

        t0 = depart
        leg1 = await route_scaled(provider, o, p, depart_at=t0.isoformat(), settings=settings, db=db, limiter=limiter)
        tick()
        t1 = t0 + _dt.timedelta(seconds=leg1["duration_s"])
        leg2 = await route_scaled(provider, p, q, depart_at=t1.isoformat(), settings=settings, db=db, limiter=limiter)
        tick()
        t2 = t1 + _dt.timedelta(seconds=leg2["duration_s"])
        leg3 = await route_scaled(provider, q, d, depart_at=t2.isoformat(), settings=settings, db=db, limiter=limiter)
        tick()

        econ = cost_svc.order_economics(
            baseline, [leg1, leg2, leg3],
            float(order.get("revenue") or 0),
            order.get("toll_option") or "driver_all",
            settings,
        )

        deadline = _deadline_dt(t0, order.get("deadline"))
        eta = t0 + _dt.timedelta(seconds=leg1["duration_s"])
        feasible = deadline is None or eta <= deadline
        latest_depart = None
        if deadline is not None:
            latest_depart = (deadline - _dt.timedelta(seconds=leg1["duration_s"])).isoformat()

        return {
            **order,
            "legs": [
                {"label": "起点→乘客上车", **{k: leg1[k] for k in ("distance_m", "duration_s")}, "path": leg1.get("path") or [], "toll_yuan": leg1.get("toll_yuan")},
                {"label": "乘客上车→下车", **{k: leg2[k] for k in ("distance_m", "duration_s")}, "path": leg2.get("path") or [], "toll_yuan": leg2.get("toll_yuan")},
                {"label": "下车→原终点", **{k: leg3[k] for k in ("distance_m", "duration_s")}, "path": leg3.get("path") or [], "toll_yuan": leg3.get("toll_yuan")},
            ],
            "eta_pickup": eta.isoformat(),
            "deadline_dt": deadline.isoformat() if deadline else None,
            "feasible": feasible,
            "latest_depart": latest_depart,
            **econ,
        }

    tasks = [_one(od) for od in orders]
    results = await asyncio.gather(*tasks)

    # 排序辅助字段
    for r in results:
        r.setdefault("net_yuan", -9999 if r.get("error") else 0)
        r.setdefault("extra_duration_s", 10 ** 9 if r.get("error") else 0)
        r.setdefault("extra_distance_m", 10 ** 9 if r.get("error") else 0)

    return {
        "baseline": {
            "distance_m": baseline["distance_m"],
            "duration_s": baseline["duration_s"],
            "toll_yuan": baseline.get("toll_yuan"),
            "path": baseline.get("path") or [],
        },
        "results": results,
        "depart_at": depart.isoformat(),
        "provider": provider.id,
    }


async def run_insert(
    provider: BaseProvider,
    db: Session,
    origin: dict,
    dest: dict,
    depart_at: str | None,
    waypoints: list[dict],
    settings: dict | None,
) -> dict:
    """在两点间插入途经点：直达 vs 插入后（整体一次规划 + 分段明细）。"""
    o = (origin["lng"], origin["lat"])
    d = (dest["lng"], dest["lat"])
    depart = _depart_dt(depart_at)
    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))

    wp = [(w["lng"], w["lat"]) for w in waypoints if w.get("lng")]
    if not wp:
        raise ValueError("至少需要一个插入点")

    baseline = await route_scaled(provider, o, d, depart_at=depart_at, settings=settings, db=db, limiter=limiter)
    combined = await route_scaled(
        provider, o, d, waypoints=wp, depart_at=depart_at, settings=settings, db=db, limiter=limiter
    )

    # 分段明细（顺序推算出发时刻）
    points = [o] + wp + [d]
    segments = []
    t = depart
    for i in range(len(points) - 1):
        seg = await route_scaled(provider, points[i], points[i + 1], depart_at=t.isoformat(), settings=settings, db=db, limiter=limiter)
        segments.append({
            "from_index": i,
            "to_index": i + 1,
            "distance_m": seg["distance_m"],
            "duration_s": seg["duration_s"],
            "toll_yuan": seg.get("toll_yuan"),
            "path": seg.get("path") or [],
        })
        t = t + _dt.timedelta(seconds=seg["duration_s"])

    fuel_delta = cost_svc.energy_cost_yuan(combined["distance_m"], settings) - cost_svc.energy_cost_yuan(baseline["distance_m"], settings)
    tolls_base = cost_svc.toll_cost_yuan(baseline, settings) or 0.0
    tolls_with = cost_svc.toll_cost_yuan(combined, settings) or 0.0

    return {
        "baseline": {
            "distance_m": baseline["distance_m"],
            "duration_s": baseline["duration_s"],
            "toll_yuan": baseline.get("toll_yuan"),
            "cost_yuan": round(cost_svc.route_cost_yuan(baseline, settings), 2),
            "path": baseline.get("path") or [],
        },
        "inserted": {
            "distance_m": combined["distance_m"],
            "duration_s": combined["duration_s"],
            "toll_yuan": combined.get("toll_yuan"),
            "cost_yuan": round(cost_svc.route_cost_yuan(combined, settings), 2),
            "path": combined.get("path") or [],
        },
        "deltas": {
            "distance_m": combined["distance_m"] - baseline["distance_m"],
            "duration_s": combined["duration_s"] - baseline["duration_s"],
            "fuel_yuan": round(fuel_delta, 2),
            "toll_yuan": round(tolls_with - tolls_base, 2),
            "cost_yuan": round(fuel_delta + (tolls_with - tolls_base), 2),
        },
        "segments": segments,
        "waypoints": waypoints,
        "depart_at": depart.isoformat(),
        "provider": provider.id,
    }
