"""config_kv 读写：providers（各服务商凭据）与 defaults（默认项）、settings（成本/时段）。"""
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
    "toll_price_per_km": 0.45,
    "rideshare_price_per_km": 1.2,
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


def get_settings(db: orm.Session) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    merged.update({k: v for k, v in get_kv(db, "settings").items() if v is not None})
    return merged


def save_settings(db: orm.Session, patch: dict) -> dict:
    current = get_settings(db)
    for k, v in (patch or {}).items():
        if k in DEFAULT_SETTINGS:
            current[k] = v
    set_kv(db, "settings", current)
    return current


def mask(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"{value[:4]}••••{value[-4:]}"
