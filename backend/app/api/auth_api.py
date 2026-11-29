"""登录注册：/api/auth/*。register-info 公开（登录页判断是否显示注册入口），其余需登录。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_creds, get_current_user, require_admin
from ..models import InviteCode, User
from ..schemas import AuthSettingsIn, ChangePasswordIn, InviteGenIn, LoginIn, RegisterIn
from ..security import new_invite_code
from ..services import auth_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/register-info")
def register_info(db: Session = Depends(get_db)):
    """公开接口：登录页据此决定显示「注册」入口与邀请码输入框。"""
    return {"has_users": auth_service.user_count(db) > 0, "mode": auth_service.effective_reg_mode(db)}


@router.post("/register")
def register(body: RegisterIn, db: Session = Depends(get_db)):
    user, err = auth_service.register_user(db, body.username, body.password, body.invite_code)
    if err:
        raise HTTPException(status_code=400, detail=err)
    token = auth_service.create_session(db, user)
    return {"token": token, "user": auth_service.user_view(user)}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalars(select(User).where(User.username == (body.username or "").strip())).first()
    if user is None or not auth_service.verify_login(user, body.password):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = auth_service.create_session(db, user)
    return {"token": token, "user": auth_service.user_view(user)}


@router.post("/logout")
def logout(
    user: User = Depends(get_current_user),
    creds=Depends(get_current_creds),
    db: Session = Depends(get_db),
):
    auth_service.drop_session(db, creds)
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return auth_service.user_view(user)


@router.post("/change-password")
def change_password(
    body: ChangePasswordIn,
    user: User = Depends(get_current_user),
    creds=Depends(get_current_creds),
    db: Session = Depends(get_db),
):
    err = auth_service.change_password(db, user, body.old_password, body.new_password, creds)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True}


# ---- 管理员：注册模式与邀请码 ----


@router.get("/settings")
def get_auth_settings(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    return {"mode": auth_service.effective_reg_mode(db)}


@router.put("/settings")
def put_auth_settings(body: AuthSettingsIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    auth_service.set_reg_mode(db, body.mode)
    return {"mode": body.mode}


@router.get("/invite-codes")
def list_invite_codes(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(InviteCode).order_by(InviteCode.id.desc())).all()
    return [auth_service.invite_code_view(r) for r in rows]


@router.post("/invite-codes")
def create_invite_codes(
    body: InviteGenIn,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = auth_service.generate_invite_codes(db, admin, body.count)
    return [auth_service.invite_code_view(r) for r in rows]


@router.delete("/invite-codes/{code_id}")
def revoke_invite_code(code_id: int, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(InviteCode, code_id)
    if row is None:
        raise HTTPException(status_code=404, detail="邀请码不存在")
    if row.used_by is not None:
        raise HTTPException(status_code=400, detail="已使用的邀请码不能删除")
    db.delete(row)
    db.commit()
    return {"ok": True}
