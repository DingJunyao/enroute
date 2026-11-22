"""时段路况系数模型。

高德/百度/腾讯 API 均不支持未来出发时间的路况预测，因此：
- 出发时间为「现在」且 provider 支持实时路况 → 直接用 API 实时结果；
- 其它情况 → 用基础耗时 × 时段系数估算。

系数为「该时段耗时 / 平峰耗时」倍率，可按工作日/周末分别配置。
"""
from datetime import datetime

# 24 小时系数（0 点~23 点），默认按大城市早晚高峰经验值
DEFAULT_WEEKDAY = [0.90, 0.85, 0.80, 0.80, 0.85, 1.00, 1.20, 1.35, 1.30, 1.15, 1.05, 1.00,
                   1.00, 1.00, 1.00, 1.00, 1.05, 1.20, 1.40, 1.35, 1.15, 1.05, 1.00, 0.95]
DEFAULT_WEEKEND = [0.95, 0.90, 0.85, 0.85, 0.90, 1.00, 1.05, 1.10, 1.10, 1.10, 1.10, 1.10,
                   1.10, 1.10, 1.10, 1.10, 1.15, 1.25, 1.30, 1.25, 1.15, 1.10, 1.05, 1.00]

WEEKDAY = "weekday"
WEEKEND = "weekend"


def _tables(settings: dict | None) -> tuple[list[float], list[float]]:
    s = settings or {}
    wd = s.get("time_factors_weekday") or DEFAULT_WEEKDAY
    we = s.get("time_factors_weekend") or DEFAULT_WEEKEND
    return wd, we


def day_kind(dt: datetime) -> str:
    # Monday=0 ... Sunday=6
    return WEEKDAY if dt.weekday() < 5 else WEEKEND


def factor_at(dt: datetime, settings: dict | None = None) -> float:
    wd, we = _tables(settings)
    table = wd if day_kind(dt) == WEEKDAY else we
    hour = dt.hour
    if 0 <= hour < 24 and len(table) == 24:
        return float(table[hour])
    return 1.0


def scale_duration(base_seconds: float, depart_at: datetime | None, settings: dict | None = None) -> int:
    """基础耗时 × 出发时段系数。depart_at 为空视为当前时间。"""
    import datetime as _dt

    if depart_at is None:
        depart_at = _dt.datetime.now()
    return max(1, round(base_seconds * factor_at(depart_at, settings)))


def factors_summary(settings: dict | None = None) -> dict:
    wd, we = _tables(settings)
    return {"weekday": wd, "weekend": we, "default_weekday": DEFAULT_WEEKDAY, "default_weekend": DEFAULT_WEEKEND}
