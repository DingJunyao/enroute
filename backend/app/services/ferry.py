"""轮渡等待模型。

高德只给出轮渡的跨江行驶时长，不提供班次/等船时间。这里按全局班次
间隔与额外缓冲估算：期望等待 = 间隔/2 + 缓冲，最坏等待 = 间隔 + 缓冲。
等待在路由服务层叠加，不进入路线缓存（缓存只存驾驶时长与轮渡段信息）。
"""
from __future__ import annotations

DEFAULT_HEADWAY_MIN = 20.0
DEFAULT_BUFFER_MIN = 5.0


def _setting(settings: dict | None, key: str, default: float) -> float:
    try:
        value = float((settings or {}).get(key, default))
    except (TypeError, ValueError):
        value = float(default)
    return max(0.0, value)


def wait_range(ferry_steps: list[dict] | None, settings: dict | None) -> dict:
    """返回轮渡次数、名称与期望/最坏等待（秒）。headway=0 表示不估算。"""
    steps = ferry_steps or []
    headway_min = _setting(settings, "ferry_headway_min", DEFAULT_HEADWAY_MIN)
    buffer_min = _setting(settings, "ferry_wait_buffer_min", DEFAULT_BUFFER_MIN)

    names: list[str] = []
    for step in steps:
        name = str(step.get("name") or "轮渡")
        if name not in names:
            names.append(name)

    count = len(steps)
    if count == 0 or headway_min <= 0:
        expected_s = 0
        max_s = 0
    else:
        expected_s = round(count * (headway_min * 30.0 + buffer_min * 60.0))
        max_s = round(count * (headway_min * 60.0 + buffer_min * 60.0))

    return {
        "count": count,
        "names": names,
        "expected_s": expected_s,
        "max_s": max_s,
        "headway_s": round(headway_min * 60.0),
        "buffer_s": round(buffer_min * 60.0),
    }


def apply_wait(route: dict, settings: dict | None) -> dict:
    """在路线结果上叠加轮渡等待；重复调用不会重复累加。"""
    out = dict(route)
    drive_s = int(out.get("duration_drive_s", out.get("duration_s", 0)) or 0)
    wait = wait_range(out.get("ferry_steps") or [], settings)
    out["duration_drive_s"] = drive_s
    out["ferry_wait_s"] = wait["expected_s"]
    out["ferry_wait_max_s"] = wait["max_s"]
    out["duration_s"] = drive_s + wait["expected_s"]
    out["duration_max_s"] = drive_s + wait["max_s"]
    out["ferry_count"] = wait["count"]
    out["ferry_names"] = wait["names"]
    out["has_ferry"] = bool(out.get("ferry_steps"))
    return out
