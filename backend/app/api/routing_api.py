"""单次驾车路线查询。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import User
from ..schemas import RouteIn
from ..services import config_service
from ..services.providers import factory
from ..services.providers.base import ProviderError
from ..services.routing_service import route_scaled

router = APIRouter(prefix="/api", tags=["routing"])


@router.post("/route")
async def route_query(body: RouteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    try:
        provider = factory.resolve(body.provider or defaults.get("routing_provider"), cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if body.origin.lng is None or body.dest.lng is None:
        raise HTTPException(status_code=400, detail="起终点坐标缺失")

    try:
        res = await route_scaled(
            provider,
            (body.origin.lng, body.origin.lat),
            (body.dest.lng, body.dest.lat),
            waypoints=[(w.lng, w.lat) for w in body.waypoints if w.lng is not None] or None,
            policy=body.policy,
            depart_at=body.depart_at,
            settings=config_service.get_settings(db, user),
            avoid_tolls=body.avoid.tolls,
            avoid_ferry=body.avoid.ferry,
            avoid_highway=body.avoid.highway,
            force=body.force,
            db=db,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return res
