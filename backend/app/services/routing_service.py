"""路由服务：provider + 缓存 + 时段缩放的统一入口。"""
from __future__ import annotations

import asyncio
import datetime as _dt
from typing import Callable

from sqlalchemy.orm import Session

from . import route_cache, time_model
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
    force: bool = False,
    db: Session | None = None,
    limiter: asyncio.Semaphore | None = None,
) -> dict:
    """原始（静态）路线，带持久化缓存。"""
    key = route_cache.cache_key(provider.id, origin, dest, waypoints, policy, realtime)
    if db is not None and not force:
        cached = route_cache.get(db, key)
        if cached is not None:
            return cached
    res = await provider.route(origin, dest, waypoints=waypoints, policy=policy, realtime=realtime, limiter=limiter)
    if db is not None:
        route_cache.put(db, key, provider.id, realtime, res)
    return res


def _resolve_depart(depart_at: str | None) -> _dt.datetime:
    if not depart_at:
        return _dt.datetime.now()
    try:
        return _dt.datetime.fromisoformat(depart_at.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return _dt.datetime.now()


def effective_realtime(provider: BaseProvider, depart_at: str | None) -> bool:
    """出发时间为空（=现在）且服务商支持实时路况时，使用实时结果。"""
    return depart_at is None and provider.capabilities.realtime_traffic


def scale_result(res: dict, depart_at: _dt.datetime, settings: dict | None) -> dict:
    """对静态结果按时段系数缩放耗时（实时结果不缩放）。"""
    if res.get("realtime"):
        return res
    scaled = dict(res)
    scaled["duration_s"] = time_model.scale_duration(res.get("duration_s", 0), depart_at, settings)
    return scaled


async def route_scaled(
    provider: BaseProvider,
    origin: LngLat,
    dest: LngLat,
    *,
    waypoints: list[LngLat] | None = None,
    policy: str = "time",
    depart_at: str | None = None,
    settings: dict | None = None,
    force: bool = False,
    db: Session | None = None,
    limiter: asyncio.Semaphore | None = None,
) -> dict:
    """路线 + 按出发时段缩放耗时。realtime 时用原始实时结果。"""
    realtime = effective_realtime(provider, depart_at)
    res = await route_raw(
        provider, origin, dest,
        waypoints=waypoints, policy=policy, realtime=realtime,
        force=force, db=db, limiter=limiter,
    )
    if realtime:
        return res
    return scale_result(res, _resolve_depart(depart_at), settings)


def make_route_fn(provider: BaseProvider, db: Session, depart_at: str | None, settings: dict | None, force: bool = False):
    """给 isochrone 用的 route_fn(origin, dest, *, policy, realtime, limiter)。"""
    depart = _resolve_depart(depart_at)

    async def fn(origin, dest, *, policy="time", realtime=False, limiter=None):
        res = await route_raw(provider, origin, dest, policy=policy, realtime=realtime, db=db, limiter=limiter, force=force)
        if realtime:
            return res
        return scale_result(res, depart, settings)

    return fn
