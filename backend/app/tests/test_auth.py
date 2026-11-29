"""登录注册与数据隔离测试：TestClient + 内存 SQLite，完全离线。

不触发 app lifespan（不使用 with 语句），不会碰真实数据库文件。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import security
from app.db import Base, get_db
from app.main import app
from app.models import Place


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    """降低 pbkdf2 迭代数，注册/登录不再拖慢测试。"""
    monkeypatch.setattr(security, "PBKDF2_ITERATIONS", 1000)


@pytest.fixture()
def db_factory():
    # StaticPool：内存库所有连接共用同一份数据
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    yield factory
    engine.dispose()


@pytest.fixture()
def client(db_factory):
    def override():
        db = db_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def _register(client: TestClient, username: str, password: str = "secret123", **extra) -> dict:
    resp = client.post("/api/auth/register", json={"username": username, "password": password, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---- 注册与登录 ----


def test_first_user_becomes_admin_then_registration_closed(client):
    info = client.get("/api/auth/register-info").json()
    assert info["has_users"] is False and info["mode"] == "open"

    admin = _register(client, "admin")
    assert admin["user"]["is_admin"] is True

    info = client.get("/api/auth/register-info").json()
    assert info["has_users"] is True and info["mode"] == "closed"

    resp = client.post("/api/auth/register", json={"username": "second", "password": "secret123"})
    assert resp.status_code == 400
    assert "注册已关闭" in resp.json()["detail"]


def test_register_validates_username_and_password(client):
    resp = client.post("/api/auth/register", json={"username": "a", "password": "secret123"})
    assert resp.status_code == 400
    resp = client.post("/api/auth/register", json={"username": "ok name", "password": "secret123"})
    assert resp.status_code == 400
    resp = client.post("/api/auth/register", json={"username": "okname", "password": "123"})
    assert resp.status_code == 400


def test_login_flow(client):
    _register(client, "alice", "secret123")
    resp = client.post("/api/auth/login", json={"username": "alice", "password": "wrong!!!"})
    assert resp.status_code == 401
    resp = client.post("/api/auth/login", json={"username": "alice", "password": "secret123"})
    assert resp.status_code == 200
    token = resp.json()["token"]

    me = client.get("/api/auth/me", headers=_auth(token))
    assert me.status_code == 200 and me.json()["username"] == "alice"

    # 改密码后旧密码失效
    resp = client.post("/api/auth/change-password", headers=_auth(token),
                       json={"old_password": "secret123", "new_password": "newpass456"})
    assert resp.status_code == 200
    assert client.post("/api/auth/login", json={"username": "alice", "password": "secret123"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "alice", "password": "newpass456"}).status_code == 200


def test_logout_invalidates_token(client):
    token = _register(client, "bob")["token"]
    assert client.get("/api/auth/me", headers=_auth(token)).status_code == 200
    assert client.post("/api/auth/logout", headers=_auth(token)).status_code == 200
    assert client.get("/api/auth/me", headers=_auth(token)).status_code == 401


def test_business_api_requires_auth(client):
    for path in ("/api/places", "/api/orders", "/api/config", "/api/analyses", "/api/settings", "/api/data/export"):
        assert client.get(path).status_code == 401, path


# ---- 注册模式与邀请码 ----


def test_invite_code_flow(client):
    admin = _register(client, "admin")["user"]
    admin_headers = {"Authorization": "Bearer " + _login(client, "admin")}

    resp = client.put("/api/auth/settings", headers=admin_headers, json={"mode": "invite"})
    assert resp.status_code == 200

    # 非管理员不能管理注册设置与邀请码
    client.put("/api/auth/settings", headers=admin_headers, json={"mode": "open"})
    token2 = _register(client, "member")["token"]
    assert client.put("/api/auth/settings", headers=_auth(token2), json={"mode": "closed"}).status_code == 403
    assert client.get("/api/auth/invite-codes", headers=_auth(token2)).status_code == 403

    # 切回邀请码模式再验证邀请码流程
    client.put("/api/auth/settings", headers=admin_headers, json={"mode": "invite"})

    # 管理员生成邀请码 → 用它注册 → 重复使用被拒
    codes = client.post("/api/auth/invite-codes", headers=admin_headers, json={"count": 2}).json()
    assert len(codes) == 2
    member2 = _register(client, "guest", invite_code=codes[0]["code"])
    assert member2["user"]["is_admin"] is False
    resp = client.post("/api/auth/register", json={"username": "guest2", "password": "secret123",
                                                   "invite_code": codes[0]["code"]})
    assert resp.status_code == 400 and "邀请码" in resp.json()["detail"]

    # 已使用的邀请码不能删除，未使用的可以
    used_id = codes[0]["id"]
    assert client.delete(f"/api/auth/invite-codes/{used_id}", headers=admin_headers).status_code == 400
    assert client.delete(f"/api/auth/invite-codes/{codes[1]['id']}", headers=admin_headers).status_code == 200

    # 管理员改回关闭后再次注册被拒
    assert client.put("/api/auth/settings", headers=admin_headers, json={"mode": "closed"}).status_code == 200
    assert client.post("/api/auth/register", json={"username": "guest3", "password": "secret123"}).status_code == 400
    assert admin["is_admin"] is True


def _login(client: TestClient, username: str, password: str = "secret123") -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return resp.json()["token"]


def _open_registration(client: TestClient) -> None:
    """首个注册者即管理员；多用户测试先把注册模式切到开放。"""
    assert client.put("/api/auth/settings", headers={"Authorization": "Bearer " + _login(client, "alice")},
                      json={"mode": "open"}).status_code == 200


# ---- 数据隔离 ----


def test_places_scoped_by_user(client):
    token_a = _register(client, "alice")["token"]
    _open_registration(client)
    token_b = _register(client, "bob")["token"]
    headers_a, headers_b = _auth(token_a), _auth(token_b)

    place_id = client.post("/api/places", headers=headers_a,
                           json={"name": "家", "lng": 116.4, "lat": 39.9}).json()["id"]

    assert [p["name"] for p in client.get("/api/places", headers=headers_a).json()] == ["家"]
    assert client.get("/api/places", headers=headers_b).json() == []
    assert client.put(f"/api/places/{place_id}", headers=headers_b, json={"name": "x"}).status_code == 404
    assert client.delete(f"/api/places/{place_id}", headers=headers_b).status_code == 404


def test_settings_per_user(client):
    token_a = _register(client, "alice")["token"]
    _open_registration(client)
    token_b = _register(client, "bob")["token"]

    resp = client.put("/api/settings", headers=_auth(token_a), json={"settings": {"unit_price": 9.9}})
    assert resp.status_code == 200 and resp.json()["settings"]["unit_price"] == 9.9

    assert client.get("/api/settings", headers=_auth(token_b)).json()["settings"]["unit_price"] == 8.0
    assert client.get("/api/settings", headers=_auth(token_a)).json()["settings"]["unit_price"] == 9.9


def test_admin_only_config_write(client):
    _register(client, "admin")
    admin_headers = {"Authorization": "Bearer " + _login(client, "admin")}
    client.put("/api/auth/settings", headers=admin_headers, json={"mode": "open"})
    member_headers = _auth(_register(client, "member")["token"])

    patch = {"defaults": {"city": "北京"}}
    assert client.put("/api/config", headers=admin_headers, json=patch).status_code == 200
    assert client.put("/api/config", headers=member_headers, json=patch).status_code == 403
    # 读是开放的（前端地图显示要用）
    assert client.get("/api/config", headers=member_headers).status_code == 200


def test_export_import_scoped(client):
    token_a = _register(client, "alice")["token"]
    _open_registration(client)
    token_b = _register(client, "bob")["token"]
    headers_a, headers_b = _auth(token_a), _auth(token_b)

    client.post("/api/places", headers=headers_a, json={"name": "公司", "lng": 116.4, "lat": 39.9})
    client.post("/api/orders", headers=headers_a, json={"name": "去机场", "revenue": 60})

    data = client.get("/api/data/export", headers=headers_a).json()
    assert len(data["places"]) == 1 and len(data["orders"]) == 1 and data["version"] == 2

    # 导入到 bob 名下（合并模式），不影响 alice
    resp = client.post("/api/data/import", headers=headers_b, json={"data": data, "mode": "merge"})
    assert resp.status_code == 200
    assert resp.json()["counts"]["places"] == 1
    assert len(client.get("/api/places", headers=headers_b).json()) == 1
    assert len(client.get("/api/places", headers=headers_a).json()) == 1

    # 替换模式：只清空当前用户的数据
    resp = client.post("/api/data/import", headers=headers_b, json={"data": {"places": []}, "mode": "replace"})
    assert resp.json()["counts"]["places"] == 0
    assert len(client.get("/api/places", headers=headers_a).json()) == 1


def test_legacy_data_inherited_by_first_user(client, db_factory):
    # 模拟多用户改造前的旧库：places 表还没有 user_id 列
    from sqlalchemy import text

    from app.migrations import run_migrations

    with db_factory() as db:
        db.execute(text("DROP TABLE places"))
        db.execute(text(
            "CREATE TABLE places (id INTEGER PRIMARY KEY, name VARCHAR(64), address VARCHAR(255),"
            " notes TEXT, lng FLOAT, lat FLOAT, created_at DATETIME, updated_at DATETIME)"
        ))
        db.execute(text("INSERT INTO places (name, lng, lat) VALUES ('旧地点', 116.4, 39.9)"))
        db.execute(text("INSERT INTO places (name, lng, lat) VALUES ('旧地点2', 116.5, 39.8)"))
        db.commit()

    # 启动迁移补列，首个注册者继承无主数据
    run_migrations(db_factory.kw["bind"])
    token = _register(client, "admin")["token"]
    places = client.get("/api/places", headers=_auth(token)).json()
    assert sorted(p["name"] for p in places) == ["旧地点", "旧地点2"]
    with db_factory() as db:
        assert all(p.user_id == 1 for p in db.query(Place).all())
