"""候选订单 CRUD。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import RideOrder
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


@router.get("")
def list_orders(db: Session = Depends(get_db)):
    return [_view(o) for o in db.scalars(select(RideOrder).order_by(RideOrder.id))]


@router.post("")
def create_order(body: OrderIn, db: Session = Depends(get_db)):
    o = RideOrder(**body.model_dump())
    db.add(o)
    db.commit()
    db.refresh(o)
    return {"id": o.id}


@router.put("/{order_id}")
def update_order(order_id: int, body: OrderIn, db: Session = Depends(get_db)):
    o = db.get(RideOrder, order_id)
    if o is None:
        raise HTTPException(status_code=404, detail="订单不存在")
    for k, v in body.model_dump().items():
        setattr(o, k, v)
    db.commit()
    return {"ok": True}


@router.delete("/{order_id}")
def delete_order(order_id: int, db: Session = Depends(get_db)):
    o = db.get(RideOrder, order_id)
    if o is None:
        raise HTTPException(status_code=404, detail="订单不存在")
    db.delete(o)
    db.commit()
    return {"ok": True}
