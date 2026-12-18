"""地点 CRUD 与 POI 搜索代理。地点按登录用户隔离。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import Place, User
from ..schemas import PlaceIn
from ..services import config_service
from ..services.providers import factory
from ..services.providers.base import ProviderError

router = APIRouter(prefix="/api/places", tags=["places"])


def _own(db: Session, user: User, place_id: int) -> Place:
    place = db.get(Place, place_id)
    if place is None or place.user_id != user.id:
        raise HTTPException(status_code=404, detail="地点不存在")
    return place


@router.get("")
def list_places(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Place).where(Place.user_id == user.id).order_by(Place.id))
    return [dict(
        id=p.id, name=p.name, address=p.address, notes=p.notes,
        lng=p.lng, lat=p.lat,
    ) for p in rows]


@router.post("")
def create_place(body: PlaceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    place = Place(user_id=user.id, name=body.name.strip(), address=body.address.strip(), notes=body.notes,
                  lng=body.lng, lat=body.lat)
    db.add(place)
    db.commit()
    db.refresh(place)
    return {"id": place.id}


@router.put("/{place_id}")
def update_place(place_id: int, body: PlaceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    place = _own(db, user, place_id)
    place.name = body.name.strip()
    place.address = body.address.strip()
    place.notes = body.notes
    place.lng = body.lng
    place.lat = body.lat
    db.commit()
    return {"ok": True}


@router.delete("/{place_id}")
def delete_place(place_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    place = _own(db, user, place_id)
    db.delete(place)
    db.commit()
    return {"ok": True}


@router.get("/search")
async def search_places(
    q: str,
    city: str | None = None,
    lng: float | None = None,
    lat: float | None = None,
    provider: str | None = None,
    db: Session = Depends(get_db),
):
    """POI 搜索（走所选或默认服务商，凭据为全局配置）。

    city 省略 → 用全局默认城市；city="全国" → 不限城市全国搜
    （采集订单重定位时地点可能在外市，默认城市限定会搜出错误的同城同名点）。"""
    cfg = config_service.get_providers_cfg(db)
    defaults = config_service.get_defaults(db)
    pid = provider or defaults.get("routing_provider") or "auto"
    try:
        p = factory.resolve(pid, cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not p.capabilities.poi_search:
        raise HTTPException(status_code=400, detail=f"{p.label} 不支持 POI 搜索")
    if city is not None and city.strip() in ("", "全国"):
        city = None
    try:
        results = await p.poi_search(q, city=city or defaults.get("city") or None,
                                     near=(lng, lat) if (lng is not None and lat is not None) else None)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"provider": p.id, "results": results}
