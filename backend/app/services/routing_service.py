"""路由服务：provider + 缓存 + 时段缩放 + 轮渡等待/避让条件的统一入口。"""
from __future__ import annotations

import asyncio
import datetime as _dt
from typing import Callable

from sqlalchemy.orm import Session

from . import cost as cost_svc
from . import ferry, route_cache, time_model
from .providers.base import BaseProvider, LngLat, ProviderError

RouteFn = Callable


async def route_raw(
    provider: BaseProvider,
    origin: LngLat,
    dest: LngLat,
    *,
    waypoints: list[LngLat] | None = None,
    policy: str = "time",
    realtime: bool = False,
    include_traffic: bool = False,
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
    force: bool = False,
    db: Session | None = None,
    limiter: asyncio.Semaphore | None = None,
) -> dict:
    """原始（静态）路线，带持久化缓存。"""
    key = route_cache.cache_key(
        provider.id, origin, dest, waypoints, policy, realtime, include_traffic,
        avoid_tolls, avoid_ferry, avoid_highway,
    )
    if db is not None and not force:
        cached = route_cache.get(db, key)
        if cached is not None:
            return cached
    res = await provider.route(
        origin, dest,
        waypoints=waypoints, policy=policy, realtime=realtime,
        include_traffic=include_traffic,
        avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
        limiter=limiter,
    )
    if db is not None:
        # 带实时路况的快照即使耗时是静态策略，也按实时缓存短 TTL
        route_cache.put(db, key, provider.id, realtime or include_traffic, res)
    return res


def _resolve_depart(depart_at: str | None) -> _dt.datetime:
    if not depart_at:
        return _dt.datetime.now()
    try:
        return _dt.datetime.fromisoformat(depart_at.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return _dt.datetime.now()


def effective_realtime(provider: BaseProvider, depart_at: str | None, policy: str = "time") -> bool:
    """出发时间为空（=现在）且服务商支持实时路况时，使用实时结果。

    实时路况只对时间优先有意义：路程/成本优先必须让服务商用各自的
    距离/收费策略，否则会被实时策略覆盖（如高德实时恒为躲避拥堵）。
    """
    return depart_at is None and provider.capabilities.realtime_traffic and policy == "time"


def scale_result(res: dict, depart_at: _dt.datetime, settings: dict | None) -> dict:
    """对静态结果按时段系数缩放耗时（实时结果不缩放）。"""
    if res.get("realtime"):
        return res
    scaled = dict(res)
    scaled["duration_s"] = time_model.scale_duration(res.get("duration_s", 0), depart_at, settings)
    return scaled


def _scale_summary(summary: dict, depart_at: _dt.datetime, settings: dict | None) -> dict:
    if summary.get("realtime"):
        return dict(summary)
    out = dict(summary)
    out["duration_s"] = time_model.scale_duration(summary.get("duration_s", 0), depart_at, settings)
    return out


def _scale_route_and_avoid(res: dict, depart_at: _dt.datetime, settings: dict | None) -> dict:
    out = dict(res)
    if not out.get("realtime"):
        out["duration_s"] = time_model.scale_duration(out.get("duration_s", 0), depart_at, settings)
    avoid = out.get("avoid")
    if isinstance(avoid, dict):
        avoid = dict(avoid)
        if isinstance(avoid.get("primary"), dict):
            avoid["primary"] = _scale_summary(avoid["primary"], depart_at, settings)
        if isinstance(avoid.get("candidates"), list):
            avoid["candidates"] = [
                _scale_summary(item, depart_at, settings) for item in avoid["candidates"]
            ]
        out["avoid"] = avoid
    return out


def _route_has_toll(route: dict) -> bool:
    toll = route.get("toll_yuan")
    if toll is not None:
        return float(toll) > 0
    return bool(route.get("toll_distance_m"))


def _route_cost_yuan(route: dict, settings: dict | None) -> float:
    return cost_svc.travel_cost_yuan(route.get("distance_m", 0), settings) + (
        cost_svc.toll_cost_yuan(route, settings) or 0.0
    )


def _summarize_route(route: dict, satisfied: dict, supported: bool) -> dict:
    strategy = route.get("strategy")
    return {
        "strategy": strategy,
        "label": route.get("strategy_label") or ("默认" if strategy is None else str(strategy)),
        "distance_m": route.get("distance_m", 0),
        "duration_s": route.get("duration_s", 0),
        "toll_yuan": route.get("toll_yuan"),
        "toll_distance_m": route.get("toll_distance_m"),
        "has_toll": _route_has_toll(route),
        "has_ferry": bool(route.get("has_ferry")),
        "ferry_steps": route.get("ferry_steps") or [],
        "realtime": bool(route.get("realtime")),
        "satisfied": satisfied,
        "supported": supported,
    }


def _ensure_avoid_meta(provider: BaseProvider, res: dict, requested: dict) -> dict:
    """未实现条件选路的服务商补一份通用避让元数据。"""
    if isinstance(res.get("avoid"), dict):
        return res
    supported = bool(getattr(provider, "supports_avoid", False))
    has_toll = _route_has_toll(res)
    satisfied = {
        "tolls": (not requested["tolls"]) or not has_toll,
        "ferry": (not requested["ferry"]) or (supported and not res.get("has_ferry")),
        "highway": (not requested["highway"]) or (supported and int(res.get("strategy") or 0) == 35),
    }
    all_ok = all(satisfied[key] for key, enabled in requested.items() if enabled)
    if any(requested.values()) and not supported:
        all_ok = False
    summary = _summarize_route(res, satisfied, supported)
    out = dict(res)
    out["has_toll"] = has_toll
    out["avoid"] = {
        "requested": requested,
        "satisfied": satisfied,
        "all_satisfied": all_ok,
        "supported": supported,
        "strategy": res.get("strategy"),
        "strategy_label": "默认" if res.get("strategy") is None else str(res.get("strategy")),
        "primary_strategy": res.get("strategy"),
        "primary_label": "默认" if res.get("strategy") is None else str(res.get("strategy")),
        "selected_is_primary": True,
        "candidates": [summary],
    }
    return out


def _apply_wait_to_avoid(res: dict, settings: dict | None) -> dict:
    avoid = res.get("avoid")
    if not isinstance(avoid, dict):
        return res
    avoid = dict(avoid)
    if isinstance(avoid.get("primary"), dict):
        primary = ferry.apply_wait(avoid["primary"], settings)
        primary["cost_yuan"] = round(_route_cost_yuan(primary, settings), 2)
        avoid["primary"] = primary
    if isinstance(avoid.get("candidates"), list):
        candidates = []
        for item in avoid["candidates"]:
            summary = ferry.apply_wait(item, settings)
            summary["cost_yuan"] = round(_route_cost_yuan(summary, settings), 2)
            candidates.append(summary)
        avoid["candidates"] = candidates
    out = dict(res)
    out["avoid"] = avoid
    return out


def _attach_avoid_tradeoff(res: dict, settings: dict | None) -> dict:
    avoid = res.get("avoid")
    if not isinstance(avoid, dict):
        return res
    primary = avoid.get("primary")
    if not isinstance(primary, dict) or avoid.get("selected_is_primary"):
        return res
    tradeoff = {
        "distance_m": int(res.get("distance_m", 0)) - int(primary.get("distance_m", 0)),
        "duration_s": int(res.get("duration_s", 0)) - int(primary.get("duration_s", 0)),
        "duration_max_s": int(res.get("duration_max_s", res.get("duration_s", 0)))
        - int(primary.get("duration_max_s", primary.get("duration_s", 0))),
        "cost_yuan": round(_route_cost_yuan(res, settings) - _route_cost_yuan(primary, settings), 2),
    }
    out = dict(res)
    avoid = dict(avoid)
    avoid["tradeoff"] = tradeoff
    out["avoid"] = avoid
    out["avoid_tradeoff"] = tradeoff
    return out


async def route_scaled(
    provider: BaseProvider,
    origin: LngLat,
    dest: LngLat,
    *,
    waypoints: list[LngLat] | None = None,
    policy: str = "time",
    depart_at: str | None = None,
    settings: dict | None = None,
    include_traffic: bool = False,
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
    force: bool = False,
    db: Session | None = None,
    limiter: asyncio.Semaphore | None = None,
) -> dict:
    """路线 + 时段缩放 + 轮渡等待 + 避让条件结果。"""
    realtime = effective_realtime(provider, depart_at, policy)
    res = await route_raw(
        provider, origin, dest,
        waypoints=waypoints, policy=policy, realtime=realtime,
        include_traffic=include_traffic,
        avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
        force=force, db=db, limiter=limiter,
    )
    requested = {
        "tolls": bool(avoid_tolls),
        "ferry": bool(avoid_ferry),
        "highway": bool(avoid_highway),
    }
    res = _scale_route_and_avoid(res, _resolve_depart(depart_at), settings)
    res = _ensure_avoid_meta(provider, res, requested)
    res = ferry.apply_wait(res, settings)
    res = _apply_wait_to_avoid(res, settings)
    res = _attach_avoid_tradeoff(res, settings)
    return res


def make_route_fn(provider: BaseProvider, db: Session, depart_at: str | None, settings: dict | None, force: bool = False):
    """给 isochrone 用的 route_fn(origin, dest, *, policy, realtime, limiter)。"""
    depart = _resolve_depart(depart_at)

    async def fn(origin, dest, *, policy="time", realtime=False, limiter=None):
        res = await route_raw(provider, origin, dest, policy=policy, realtime=realtime, db=db, limiter=limiter, force=force)
        if realtime:
            return res
        return scale_result(res, depart, settings)

    return fn
