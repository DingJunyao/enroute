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
from . import traffic as traffic_svc
from .routing_service import route_scaled
from .providers.base import BaseProvider, ProviderError

POLICY_CHOICES = ("time", "distance", "cost")

# 截止时间只精确到分钟（HH:MM），允许同一分钟内的秒级误差；
# 否则「18:00 出发、18:00 截止、上车点就在起点」会被 1 秒耗时判成来不及。
DEADLINE_TOLERANCE_S = 60

# 载客段默认策略：乘客承担全部高速费才优先时间；司机全担/对半分担都先控成本。
DEFAULT_ORDER_POLICY = {
    "driver_all": "cost",
    "share_50": "cost",
    "passenger_pays": "time",
}


def default_order_policy(toll_option: str | None) -> str:
    """按高速费承担方式给出载客段默认策略。"""
    return DEFAULT_ORDER_POLICY.get(toll_option or "driver_all", "cost")


def resolve_order_policy(toll_option: str | None, choice: str | None) -> str:
    """choice 为 auto/空时用默认策略，否则采用用户手动指定的策略。"""
    if choice in POLICY_CHOICES:
        return choice
    return default_order_policy(toll_option)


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


def _ceil_minute(value: _dt.datetime) -> _dt.datetime:
    """向上取整到分钟：用于「最晚出发」展示，保证按分钟显示的时刻真的来得及。"""
    value = value.replace(microsecond=0)
    if value.second:
        value = value.replace(second=0) + _dt.timedelta(minutes=1)
    return value


async def run_compare(
    provider: BaseProvider,
    db: Session,
    origin: dict,
    dest: dict,
    depart_at: str | None,
    orders: list[dict],
    settings: dict | None,
    progress_cb=None,
    baseline_policy: str = "cost",
    pickup_leg_policy: str = "cost",
    final_leg_policy: str = "cost",
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
) -> dict:
    """对比多个候选订单。

    origin/dest: {name, lng, lat}; orders: [{id, name, pickup{lng,lat,name}, dropoff{...},
    mode, revenue, toll_option, deadline, policy}]，坐标缺失的订单直接标记不可用。

    路线策略按段生效：
    - baseline_policy：原计划直达路线；
    - pickup_leg_policy：去接乘客（起点→上车点），司机自己的行程；
    - final_leg_policy：送完乘客（下车点→原终点），司机自己的行程；
    - order.policy：载客段（上车点→下车点）。缺省/auto 时按高速费承担方式：
      乘客承担全部→时间优先，司机全担/对半分担→成本优先。
    """
    o = (origin["lng"], origin["lat"])
    d = (dest["lng"], dest["lat"])
    depart = _depart_dt(depart_at)
    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))

    baseline = await route_scaled(
        provider, o, d, policy=baseline_policy, depart_at=depart_at, settings=settings,
        avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
        db=db, limiter=limiter,
    )

    total_units = 1 + len(orders) * 3
    done_units = 1

    def tick():
        nonlocal done_units
        done_units += 1
        if progress_cb:
            progress_cb(done_units / total_units)

    def leg_view(leg: dict, label: str, policy: str) -> dict:
        fuel = cost_svc.travel_cost_yuan(leg.get("distance_m", 0), settings)
        toll = cost_svc.toll_cost_yuan(leg, settings) or 0.0
        return {
            "label": label,
            "distance_m": leg.get("distance_m", 0),
            "duration_s": leg.get("duration_s", 0),
            "toll_yuan": leg.get("toll_yuan"),
            "toll_distance_m": leg.get("toll_distance_m"),
            "fuel_yuan": round(fuel, 2),
            "toll_cost_yuan": round(toll, 2),
            "cost_yuan": round(fuel + toll, 2),
            "policy": policy,
            "path": leg.get("path") or [],
            "has_ferry": bool(leg.get("has_ferry")),
            "avoided_ferry": bool(leg.get("avoided_ferry")),
            **_timing_fields(leg),
        }

    origin_label = origin.get("name") or "起点"
    dest_label = dest.get("name") or "终点"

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

        choice = order.get("policy") or "auto"
        row_policy = resolve_order_policy(order.get("toll_option"), choice)
        policy_source = "manual" if choice in POLICY_CHOICES else "auto"

        t0 = depart
        legs_done = 0
        try:
            # 首段沿用用户选择的出发时刻；「现在出发」时仍可走实时路况
            leg1 = await route_scaled(
                provider, o, p, policy=pickup_leg_policy, depart_at=depart_at,
                settings=settings,
                avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
                db=db, limiter=limiter,
            )
            legs_done += 1
            tick()
            t1 = t0 + _dt.timedelta(seconds=leg1["duration_s"])
            leg2 = await route_scaled(
                provider, p, q, policy=row_policy, depart_at=t1.isoformat(),
                settings=settings,
                avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
                db=db, limiter=limiter,
            )
            legs_done += 1
            tick()
            t2 = t1 + _dt.timedelta(seconds=leg2["duration_s"])
            leg3 = await route_scaled(
                provider, q, d, policy=final_leg_policy, depart_at=t2.isoformat(),
                settings=settings,
                avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
                db=db, limiter=limiter,
            )
            legs_done += 1
            tick()
        except ProviderError as exc:
            # 单个订单规划失败（限流重试后仍失败等）不拖垮整单对比，
            # 标记该单不可用并补齐进度，其余订单继续
            done_units += 3 - legs_done
            if progress_cb:
                progress_cb(done_units / total_units)
            return {**order, "error": str(exc), "feasible": False}

        leg_views = [
            leg_view(leg1, f"{origin_label} → {pickup.get('name') or '乘客上车点'}", pickup_leg_policy),
            leg_view(leg2, f"{pickup.get('name') or '乘客上车点'} → {dropoff.get('name') or '乘客下车点'}", row_policy),
            leg_view(leg3, f"{dropoff.get('name') or '乘客下车点'} → {dest_label}", final_leg_policy),
        ]

        econ = cost_svc.order_economics(
            baseline, [leg1, leg2, leg3],
            float(order.get("revenue") or 0),
            order.get("toll_option") or "driver_all",
            settings,
            passenger_leg_index=1,
        )

        deadline = _deadline_dt(t0, order.get("deadline"))
        # 截止时间只约束「到达上车点」这一刻，不参与载客段/送完段的耗时
        eta = t0 + _dt.timedelta(seconds=leg1["duration_s"])
        eta_max = t0 + _dt.timedelta(seconds=leg1.get("duration_max_s", leg1["duration_s"]))
        arrival_delta_s = None
        arrival_delta_max_s = None
        feasible = True
        deadline_risk = False
        latest_depart = None
        latest_depart_safe = None
        if deadline is not None:
            arrival_delta_s = int((eta - deadline).total_seconds())
            arrival_delta_max_s = int((eta_max - deadline).total_seconds())
            feasible = arrival_delta_s <= DEADLINE_TOLERANCE_S
            deadline_risk = feasible and arrival_delta_max_s > DEADLINE_TOLERANCE_S
            latest = _ceil_minute(deadline - _dt.timedelta(seconds=leg1["duration_s"]))
            if latest > deadline:
                latest = deadline
            latest_depart = latest.isoformat()
            safe = _ceil_minute(deadline - _dt.timedelta(seconds=leg1.get("duration_max_s", leg1["duration_s"])))
            if safe > deadline:
                safe = deadline
            latest_depart_safe = safe.isoformat()

        total_duration_max_s = sum(
            int(leg.get("duration_max_s", leg.get("duration_s", 0)) or 0)
            for leg in (leg1, leg2, leg3)
        )
        baseline_max_s = int(baseline.get("duration_max_s", baseline.get("duration_s", 0)) or 0)

        return {
            **order,
            "policy": row_policy,
            "policy_choice": choice,
            "policy_source": policy_source,
            "legs": leg_views,
            "eta_pickup": eta.isoformat(),
            "eta_pickup_max": eta_max.isoformat(),
            "deadline_dt": deadline.isoformat() if deadline else None,
            "arrival_delta_s": arrival_delta_s,
            "arrival_delta_max_s": arrival_delta_max_s,
            "feasible": feasible,
            "deadline_risk": deadline_risk,
            "latest_depart": latest_depart,
            "latest_depart_safe": latest_depart_safe,
            "total_duration_max_s": total_duration_max_s,
            "extra_duration_max_s": total_duration_max_s - baseline_max_s,
            **econ,
        }

    tasks = [_one(od) for od in orders]
    results = await asyncio.gather(*tasks)

    # 排序辅助字段
    for r in results:
        r.setdefault("net_yuan", -9999 if r.get("error") else 0)
        r.setdefault("extra_duration_s", 10 ** 9 if r.get("error") else 0)
        r.setdefault("extra_distance_m", 10 ** 9 if r.get("error") else 0)

    baseline_fuel = cost_svc.travel_cost_yuan(baseline.get("distance_m", 0), settings)
    baseline_toll = cost_svc.toll_cost_yuan(baseline, settings) or 0.0
    return {
        "baseline": {
            "distance_m": baseline["distance_m"],
            "duration_s": baseline["duration_s"],
            "toll_yuan": baseline.get("toll_yuan"),
            "fuel_yuan": round(baseline_fuel, 2),
            "toll_cost_yuan": round(baseline_toll, 2),
            "cost_yuan": round(baseline_fuel + baseline_toll, 2),
            "path": baseline.get("path") or [],
            "policy": baseline_policy,
            "has_ferry": bool(baseline.get("has_ferry")),
            "avoided_ferry": bool(baseline.get("avoided_ferry")),
            **_timing_fields(baseline),
        },
        "results": results,
        "policies": {
            "baseline": baseline_policy,
            "pickup": pickup_leg_policy,
            "final": final_leg_policy,
        },
        "order_policy_defaults": DEFAULT_ORDER_POLICY,
        "depart_at": depart.isoformat(),
        "provider": provider.id,
    }


def _concat_paths(segments: list[dict]) -> list[list[float]]:
    """把逐段路径拼成整条插入后路线（相邻段重合点去重）。"""
    path: list[list[float]] = []
    for seg in segments:
        pts = seg.get("path") or []
        if path and pts and path[-1] == pts[0]:
            pts = pts[1:]
        path.extend(pts)
    return path


def _timing_fields(route: dict) -> dict:
    """路线耗时区间/轮渡/避让元数据的通用输出字段。"""
    return {
        "duration_drive_s": int(route.get("duration_drive_s", route.get("duration_s", 0)) or 0),
        "duration_max_s": int(route.get("duration_max_s", route.get("duration_s", 0)) or 0),
        "ferry_count": int(route.get("ferry_count", 0) or 0),
        "ferry_names": route.get("ferry_names") or [],
        "ferry_wait_s": int(route.get("ferry_wait_s", 0) or 0),
        "ferry_wait_max_s": int(route.get("ferry_wait_max_s", 0) or 0),
        "has_toll": bool(route.get("has_toll")),
        "avoid": route.get("avoid") or {},
        "avoid_tradeoff": route.get("avoid_tradeoff"),
    }


def _aggregate_avoid(segments: list[dict], requested: dict) -> dict:
    avoids = [s.get("avoid") for s in segments if isinstance(s.get("avoid"), dict)]
    if not avoids:
        return {}
    satisfied = {
        key: all(bool(item.get("satisfied", {}).get(key, True)) for item in avoids)
        for key in ("tolls", "ferry", "highway")
    }
    tradeoffs = [s.get("avoid_tradeoff") for s in segments if isinstance(s.get("avoid_tradeoff"), dict)]
    tradeoff = None
    if tradeoffs:
        tradeoff = {
            "distance_m": sum(int(item.get("distance_m", 0)) for item in tradeoffs),
            "duration_s": sum(int(item.get("duration_s", 0)) for item in tradeoffs),
            "duration_max_s": sum(int(item.get("duration_max_s", 0)) for item in tradeoffs),
            "cost_yuan": round(sum(float(item.get("cost_yuan", 0)) for item in tradeoffs), 2),
        }
    return {
        "requested": requested,
        "satisfied": satisfied,
        "all_satisfied": all(satisfied[key] for key, enabled in requested.items() if enabled),
        "supported": all(bool(item.get("supported", False)) for item in avoids),
        "candidates": [],
        "candidate_count": sum(len(item.get("candidates") or []) for item in avoids),
        "tradeoff": tradeoff,
    }


async def run_insert(
    provider: BaseProvider,
    db: Session,
    origin: dict,
    dest: dict,
    depart_at: str | None,
    waypoints: list[dict],
    settings: dict | None,
    policy: str = "time",
    segment_policies: list[str] | None = None,
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
) -> dict:
    """在两点间插入途经点：直达 vs 插入后（逐段规划后汇总）。

    policy 用于直达路线，并作为各路段策略的默认值；segment_policies 可按
    路段覆盖（长度 = 插入点数 + 1）。插入后的总里程/耗时/成本由各路段
    实际规划结果汇总，保证与分段明细一致。
    """
    o = (origin["lng"], origin["lat"])
    d = (dest["lng"], dest["lat"])
    depart = _depart_dt(depart_at)
    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))
    requested = {"tolls": bool(avoid_tolls), "ferry": bool(avoid_ferry), "highway": bool(avoid_highway)}

    wp = [(w["lng"], w["lat"]) for w in waypoints if w.get("lng")]
    if not wp:
        raise ValueError("至少需要一个插入点")

    points = [o] + wp + [d]
    leg_count = len(points) - 1
    if segment_policies is not None and len(segment_policies) != leg_count:
        raise ValueError("分段策略数量与路段数不一致")
    leg_policies = list(segment_policies) if segment_policies else [policy] * leg_count

    baseline = await route_scaled(
        provider, o, d, policy=policy, depart_at=depart_at, settings=settings,
        include_traffic=depart_at is None,
        avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
        db=db, limiter=limiter,
    )
    baseline_traffic, baseline_traffic_source = traffic_svc.for_route(baseline, depart, settings)

    # 分段明细（顺序推算出发时刻；首段沿用原始出发时刻，仍可使用实时路况）
    segments = []
    tolls_with = 0.0
    toll_known = False
    t = depart
    for i in range(leg_count):
        leg_depart = depart_at if i == 0 else t.isoformat()
        seg = await route_scaled(
            provider, points[i], points[i + 1], policy=leg_policies[i],
            depart_at=leg_depart, settings=settings,
            include_traffic=leg_depart is None,
            avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
            db=db, limiter=limiter,
        )
        if seg.get("toll_yuan") is not None or seg.get("toll_distance_m"):
            toll_known = True
        fuel_yuan = cost_svc.travel_cost_yuan(seg["distance_m"], settings)
        toll_cost_yuan = cost_svc.toll_cost_yuan(seg, settings) or 0.0
        tolls_with += toll_cost_yuan
        seg_traffic, traffic_source = traffic_svc.for_route(seg, t, settings)
        segments.append({
            "from_index": i,
            "to_index": i + 1,
            "distance_m": seg["distance_m"],
            "duration_s": seg["duration_s"],
            "toll_yuan": seg.get("toll_yuan"),
            "fuel_yuan": round(fuel_yuan, 2),
            "toll_cost_yuan": round(toll_cost_yuan, 2),
            "cost_yuan": round(fuel_yuan + toll_cost_yuan, 2),
            "path": seg.get("path") or [],
            "policy": leg_policies[i],
            "traffic": seg_traffic,
            "traffic_source": traffic_source,
            "has_ferry": bool(seg.get("has_ferry")),
            "avoided_ferry": bool(seg.get("avoided_ferry")),
            **_timing_fields(seg),
        })
        t = t + _dt.timedelta(seconds=seg["duration_s"])

    inserted_distance = sum(s["distance_m"] for s in segments)
    inserted_duration = sum(s["duration_s"] for s in segments)
    inserted_duration_max = sum(s["duration_max_s"] for s in segments)
    inserted_drive_duration = sum(s["duration_drive_s"] for s in segments)
    inserted_wait = sum(s["ferry_wait_s"] for s in segments)
    inserted_wait_max = sum(s["ferry_wait_max_s"] for s in segments)
    inserted_ferry_count = sum(s["ferry_count"] for s in segments)
    inserted_ferry_names: list[str] = []
    for seg in segments:
        for name in seg["ferry_names"]:
            if name not in inserted_ferry_names:
                inserted_ferry_names.append(name)
    inserted_traffic = traffic_svc.merge_segments([item for s in segments for item in s["traffic"]])
    sources = {s["traffic_source"] for s in segments}
    inserted_traffic_source = next(iter(sources)) if len(sources) == 1 else ("mixed" if sources else "estimated")
    inserted_has_ferry = any(s["has_ferry"] for s in segments)
    inserted_avoided_ferry = any(s["avoided_ferry"] for s in segments)
    fuel_delta = (
        cost_svc.travel_cost_yuan(inserted_distance, settings)
        - cost_svc.travel_cost_yuan(baseline["distance_m"], settings)
    )
    tolls_base = cost_svc.toll_cost_yuan(baseline, settings) or 0.0

    return {
        "baseline": {
            "distance_m": baseline["distance_m"],
            "duration_s": baseline["duration_s"],
            "toll_yuan": baseline.get("toll_yuan"),
            "cost_yuan": round(cost_svc.route_cost_yuan(baseline, settings), 2),
            "path": baseline.get("path") or [],
            "traffic": baseline_traffic,
            "traffic_source": baseline_traffic_source,
            "has_ferry": bool(baseline.get("has_ferry")),
            "avoided_ferry": bool(baseline.get("avoided_ferry")),
            **_timing_fields(baseline),
        },
        "inserted": {
            "distance_m": inserted_distance,
            "duration_s": inserted_duration,
            "duration_drive_s": inserted_drive_duration,
            "duration_max_s": inserted_duration_max,
            "ferry_count": inserted_ferry_count,
            "ferry_names": inserted_ferry_names,
            "ferry_wait_s": inserted_wait,
            "ferry_wait_max_s": inserted_wait_max,
            "toll_yuan": round(tolls_with, 2) if toll_known else None,
            "cost_yuan": round(cost_svc.travel_cost_yuan(inserted_distance, settings) + tolls_with, 2),
            "path": _concat_paths(segments),
            "traffic": inserted_traffic,
            "traffic_source": inserted_traffic_source,
            "has_ferry": inserted_has_ferry,
            "avoided_ferry": inserted_avoided_ferry,
            "avoid": _aggregate_avoid(segments, requested),
        },
        "deltas": {
            "distance_m": inserted_distance - baseline["distance_m"],
            "duration_s": inserted_duration - baseline["duration_s"],
            "duration_max_s": inserted_duration_max - int(baseline.get("duration_max_s", baseline["duration_s"])),
            "fuel_yuan": round(fuel_delta, 2),
            "toll_yuan": round(tolls_with - tolls_base, 2),
            "cost_yuan": round(fuel_delta + (tolls_with - tolls_base), 2),
        },
        "segments": segments,
        "waypoints": waypoints,
        "policy": policy,
        "segment_policies": leg_policies,
        "depart_at": depart.isoformat(),
        "provider": provider.id,
    }
