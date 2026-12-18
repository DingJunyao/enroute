"""路线结果持久化缓存（SQLite）。缓存的是「静态」路线结果，跨时段复用。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..models import RouteCache

REALTIME_TTL_S = 300
NORMAL_TTL_S = 86400


CACHE_VERSION = "v6"  # v6: 成本优先新增免费路线兜底，旧 cost 缓存基线语义已变


def cache_key(
    provider_id: str,
    origin: tuple[float, float],
    dest: tuple[float, float],
    waypoints: list[tuple[float, float]] | None,
    policy: str,
    realtime: bool,
    include_traffic: bool = False,
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
) -> str:
    def fmt(p) -> str:
        return f"{p[0]:.6f},{p[1]:.6f}"

    raw = "|".join([
        CACHE_VERSION,
        provider_id,
        fmt(origin),
        fmt(dest),
        ";".join(fmt(w) for w in (waypoints or [])),
        policy,
        "1" if realtime else "0",
        "1" if include_traffic else "0",
        f"a{int(avoid_tolls)}{int(avoid_ferry)}{int(avoid_highway)}",
    ])
    return hashlib.sha1(raw.encode()).hexdigest()


def _is_fresh(row: RouteCache) -> bool:
    ttl = REALTIME_TTL_S if row.realtime else NORMAL_TTL_S
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - created < timedelta(seconds=ttl)


def get(db: Session, key: str) -> dict | None:
    row = db.get(RouteCache, key)
    if row is None or not _is_fresh(row):
        return None
    return row.payload


def put(db: Session, key: str, provider_id: str, realtime: bool, payload: dict) -> None:
    row = db.get(RouteCache, key)
    if row is None:
        row = RouteCache(cache_key=key, provider=provider_id, realtime=1 if realtime else 0, payload=payload)
        db.add(row)
    else:
        row.payload = payload
        row.provider = provider_id
        row.realtime = 1 if realtime else 0
    db.commit()


def stats(db: Session) -> dict:
    n = db.query(RouteCache).count()
    return {"route_cache_count": n}
