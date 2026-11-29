"""config_kv 读写：providers（各服务商凭据，全局）与 defaults（默认项，全局）。

settings（成本/时段）已改为每用户独立，存 users.settings，见 get_settings/save_settings。
"""
from __future__ import annotations

import sqlalchemy.orm as orm

from ..models import KV

PROVIDER_IDS = ("amap", "baidu", "tencent", "mock")

DEFAULT_PROVIDERS: dict = {"amap": {}, "baidu": {}, "tencent": {}, "mock": {}}
DEFAULT_DEFAULTS: dict = {
    "routing_provider": "auto",   # auto | amap | baidu | tencent | mock
    "display_engine": "leaflet",  # leaflet | amap  （Leaflet 默认，AMap JSAPI 可选）
    "tile_source": "amap",        # amap | tencent | tianditu | osm | baidu
    "tianditu_tk": "",            # 天地图 tk（Leaflet 天地图瓦片用）
    "city": "",                   # POI 搜索默认城市
}
DEFAULT_SETTINGS: dict = {
    "vehicle_type": "fuel",
    "consumption_per_100": 7.5,
    "unit_price": 8.0,
    "cost_dim": "energy",           # energy 仅能耗 | total 全成本（每公里总用车成本）
    "cost_per_km_total": 1.0,       # 元/km，能耗+维保+折旧+保险等综合
    "toll_price_per_km": 0.45,
    "rideshare_price_per_km": 1.2,
    "ferry_headway_min": 20,        # 轮渡班次间隔（分钟），0 = 不估算等待
    "ferry_wait_buffer_min": 5,     # 轮渡额外等待缓冲（分钟）
    "time_factors_weekday": None,   # None = 用 time_model 内置默认
    "time_factors_weekend": None,
}


def get_kv(db: orm.Session, key: str) -> dict:
    row = db.get(KV, key)
    return dict(row.value) if row and row.value else {}


def set_kv(db: orm.Session, key: str, value: dict) -> None:
    row = db.get(KV, key)
    if row is None:
        db.add(KV(key=key, value=value))
    else:
        row.value = value
    db.commit()


def get_providers_cfg(db: orm.Session) -> dict:
    stored = get_kv(db, "providers")
    merged = {k: dict(v or {}) for k, v in DEFAULT_PROVIDERS.items()}
    for k, v in (stored or {}).items():
        if isinstance(v, dict):
            merged.setdefault(k, {}).update(v)
        else:
            merged[k] = v
    return merged


def save_providers_cfg(db: orm.Session, patch: dict) -> dict:
    """合并写入：仅更新出现的字段，None 表示清除该字段。"""
    current = get_providers_cfg(db)
    for pid, fields in (patch or {}).items():
        if pid not in current or not isinstance(fields, dict):
            continue
        for k, v in fields.items():
            if v is None:
                current[pid].pop(k, None)
            else:
                current[pid][k] = str(v).strip()
    set_kv(db, "providers", current)
    return current


def get_defaults(db: orm.Session) -> dict:
    merged = dict(DEFAULT_DEFAULTS)
    merged.update({k: v for k, v in get_kv(db, "defaults").items() if v is not None})
    return merged


def save_defaults(db: orm.Session, patch: dict) -> dict:
    current = get_defaults(db)
    for k, v in (patch or {}).items():
        if k in DEFAULT_DEFAULTS or k in ("time_factors_weekday", "time_factors_weekend"):
            current[k] = v
    set_kv(db, "defaults", current)
    return current


def get_settings(db: orm.Session, user) -> dict:
    """成本/时段设置为每用户独立（存 users.settings），未登录传 None 用默认值。"""
    merged = dict(DEFAULT_SETTINGS)
    stored = (user.settings if user is not None else None) or {}
    merged.update({k: v for k, v in stored.items() if v is not None})
    return merged


def save_settings(db: orm.Session, user, patch: dict) -> dict:
    current = get_settings(db, user)
    for k, v in (patch or {}).items():
        if k in DEFAULT_SETTINGS:
            current[k] = v
    if user is not None:
        user.settings = current  # 整体重赋值，避免 JSON 列原地修改不落库
        db.commit()
    return current


def mask(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"{value[:4]}••••{value[-4:]}"
