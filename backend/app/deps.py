"""FastAPI 依赖：从 Authorization: Bearer <token> 解析登录用户。"""
from __future__ import annotations

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .db import get_db
from .models import User
from .services import auth_service

# auto_error=False：拿不到头时自己抛 401，保持 {"detail": 中文} 的统一错误结构
_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if creds is None:
        raise HTTPException(status_code=401, detail="未登录")
    user = auth_service.authenticate(db, creds.credentials)
    if user is None:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def get_current_creds(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    _: User = Depends(get_current_user),
) -> str | None:
    """登录态下的原始 token（logout 撤销会话、改密码保留当前设备用）。"""
    return creds.credentials if creds else None
