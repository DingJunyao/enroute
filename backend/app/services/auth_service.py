"""登录注册与会话管理。

规则：
- 首个注册的账号自动成为管理员；
- 之后注册受管理员设置的注册模式控制：open 开放 / invite 邀请码 / closed 关闭；
- 存量数据（多用户改造前没有 user_id 的行）在首个账号注册时全部划归该账号（管理员）。
"""
from __future__ import annotations

from datetime import timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config_service
from .. import security
from ..db import utcnow
from ..models import Analysis, AuthSession, InviteCode, InsertContour, Place, RideOrder, User

TOKEN_TTL_DAYS = 30
TOKEN_SLIDE_DAYS = 7  # 剩余有效期不足此值时顺延，避免每个请求都写库

REG_MODES = ("open", "invite", "closed")


def effective_reg_mode(db: Session) -> str:
    """注册模式：管理员未设置过时，没有用户则开放（为了让首个管理员诞生），否则默认关闭。"""
    stored = config_service.get_kv(db, "auth").get("mode")
    if stored in REG_MODES:
        return stored
    has_users = db.scalar(select(func.count()).select_from(User)) or 0
    return "open" if has_users == 0 else "closed"


def set_reg_mode(db: Session, mode: str) -> None:
    config_service.set_kv(db, "auth", {"mode": mode})


def user_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(User)) or 0


def verify_login(user: User, password: str) -> bool:
    return security.verify_password(password, user.password_hash)


def user_view(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "is_admin": user.is_admin,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _validate_username(username: str) -> str | None:
    if not 2 <= len(username) <= 24:
        return "用户名需 2~24 个字符"
    if any(ch.isspace() for ch in username):
        return "用户名不能包含空白字符"
    return None


def register_user(db: Session, username: str, password: str, invite_code: str | None = None) -> tuple[User | None, str | None]:
    """返回 (user, 错误信息)；成功时错误信息为 None，失败时 user 为 None。"""
    username = (username or "").strip()
    if err := _validate_username(username):
        return None, err
    if len(password or "") < 6:
        return None, "密码至少 6 位"
    dup = db.scalars(select(User).where(func.lower(User.username) == username.lower())).first()
    if dup is not None:
        return None, "用户名已存在"

    first = user_count(db) == 0
    code_row: InviteCode | None = None
    if not first:
        mode = effective_reg_mode(db)
        if mode == "closed":
            return None, "注册已关闭，请联系管理员"
        if mode == "invite":
            code_row = db.scalars(
                select(InviteCode).where(InviteCode.code == (invite_code or "").strip().upper())
            ).first()
            if code_row is None or code_row.used_by is not None:
                return None, "邀请码无效或已被使用"

    user = User(username=username, password_hash=security.hash_password(password), is_admin=first, settings={})
    db.add(user)
    db.flush()  # 取 user.id

    if code_row is not None:
        code_row.used_by = user.id
        code_row.used_at = utcnow()
    if first:
        _inherit_legacy_data(db, user)
    db.commit()
    return user, None


def _inherit_legacy_data(db: Session, user: User) -> None:
    """多用户升级前遗留的无主数据（user_id 为空）全部划给首个注册的管理员。"""
    for model in (Place, RideOrder, Analysis, InsertContour):
        db.query(model).filter(model.user_id.is_(None)).update(
            {model.user_id: user.id}, synchronize_session=False
        )
    # 旧的 config_kv settings 划为管理员个人的成本/时段设置
    legacy_settings = config_service.get_kv(db, "settings")
    if legacy_settings and not user.settings:
        user.settings = dict(legacy_settings)


def authenticate(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = db.get(AuthSession, security.token_hash(token))
    if row is None:
        return None
    now = utcnow()
    # SQLite 存回的 DateTime 不带 tzinfo，按 UTC 补齐再比较
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires < now:
        db.delete(row)
        db.commit()
        return None
    user = db.get(User, row.user_id)
    if user is None:
        db.delete(row)
        db.commit()
        return None
    if expires < now + timedelta(days=TOKEN_SLIDE_DAYS):
        row.expires_at = now + timedelta(days=TOKEN_TTL_DAYS)
        db.commit()
    return user


def create_session(db: Session, user: User) -> str:
    token = security.new_token()
    db.add(AuthSession(
        token_hash=security.token_hash(token),
        user_id=user.id,
        created_at=utcnow(),
        expires_at=utcnow() + timedelta(days=TOKEN_TTL_DAYS),
    ))
    db.commit()
    return token


def drop_session(db: Session, token: str | None) -> None:
    if not token:
        return
    row = db.get(AuthSession, security.token_hash(token))
    if row is not None:
        db.delete(row)
        db.commit()


def change_password(db: Session, user: User, old_password: str, new_password: str, current_token: str | None) -> str | None:
    """改密码并撤销其它设备的会话（保留当前登录）。返回错误信息或 None。"""
    if not security.verify_password(old_password, user.password_hash):
        return "原密码不正确"
    if len(new_password or "") < 6:
        return "新密码至少 6 位"
    user.password_hash = security.hash_password(new_password)
    current_hash = security.token_hash(current_token or "")
    for row in db.scalars(select(AuthSession).where(AuthSession.user_id == user.id)):
        if row.token_hash != current_hash:
            db.delete(row)
    db.commit()
    return None


def generate_invite_codes(db: Session, admin: User, count: int) -> list[InviteCode]:
    rows = [InviteCode(code=security.new_invite_code(), created_by=admin.id) for _ in range(max(1, min(count, 20)))]
    db.add_all(rows)
    db.commit()
    return rows


def invite_code_view(row: InviteCode) -> dict:
    return {
        "id": row.id,
        "code": row.code,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "used_by": row.used_by,
        "used_at": row.used_at.isoformat() if row.used_at else None,
    }
