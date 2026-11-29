"""密码哈希与登录 token：全部标准库实现，不引入新依赖。

密码存 pbkdf2_sha256（格式 `algo$iterations$salt$hash`，便于将来升级迭代数）；
登录 token 只把 SHA256 哈希入库，原始 token 仅下发一次、存前端 localStorage。
"""
from __future__ import annotations

import base64
import hashlib
import secrets

PBKDF2_ITERATIONS = 120_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    salt_b64 = base64.b64encode(salt).decode()
    hash_b64 = base64.b64encode(digest).decode()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_b64}${hash_b64}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations))
        return secrets.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_invite_code() -> str:
    """形如 A3F9-C21B 的短邀请码，方便口头/聊天转述。"""
    half = secrets.token_hex(2).upper()
    return f"{half}-{secrets.token_hex(2).upper()}"
