"""候选订单 CRUD。订单按登录用户隔离。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import RideOrder, User
from ..schemas import OrderIn

router = APIRouter(prefix="/api/orders", tags=["orders"])


def _view(o: RideOrder) -> dict:
    return dict(
        id=o.id, name=o.name,
        pickup_name=o.pickup_name, pickup_lng=o.pickup_lng, pickup_lat=o.pickup_lat,
        dropoff_name=o.dropoff_name, dropoff_lng=o.dropoff_lng, dropoff_lat=o.dropoff_lat,
        mode=o.mode, revenue=o.revenue, toll_option=o.toll_option,
        deadline=o.deadline, notes=o.notes,
    )


def _own(db: Session, user: User, order_id: int) -> RideOrder:
    o = db.get(RideOrder, order_id)
    if o is None or o.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    return o


@router.get("")
def list_orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(RideOrder).where(RideOrder.user_id == user.id).order_by(RideOrder.id))
    return [_view(o) for o in rows]


@router.post("")
def create_order(body: OrderIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = RideOrder(user_id=user.id, **body.model_dump())
    db.add(o)
    db.commit()
    db.refresh(o)
    return {"id": o.id}


@router.put("/{order_id}")
def update_order(order_id: int, body: OrderIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = _own(db, user, order_id)
    for k, v in body.model_dump().items():
        setattr(o, k, v)
    db.commit()
    return {"ok": True}


@router.delete("/{order_id}")
def delete_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = _own(db, user, order_id)
    db.delete(o)
    db.commit()
    return {"ok": True}
