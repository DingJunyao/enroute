"""路线路况分段。

实时结果（当前出发 + 支持实时路况的服务商）优先使用服务商返回的 TMC/路况段；
其余情况按出发时刻的时段系数，沿路线逐段估算拥堵等级。
"""
from __future__ import annotations

import datetime as _dt

from . import geo, time_model

SMOOTH = "smooth"
SLOW = "slow"
CONGESTED = "congested"
SEVERE = "severe"


def level_from_factor(factor: float) -> str:
    """时段耗时倍率 → 路况等级。"""
    if factor >= 1.35:
        return SEVERE
    if factor >= 1.20:
        return CONGESTED
    if factor >= 1.05:
        return SLOW
    return SMOOTH


def merge_segments(segments: list[dict]) -> list[dict]:
    """合并相邻同级路况段，减少覆盖物数量。"""
    out: list[dict] = []
    for seg in segments:
        pts = seg.get("path") or []
        if len(pts) < 2:
            continue
        level = seg.get("level") or SMOOTH
        if out and out[-1]["level"] == level:
            tail = out[-1]["path"]
            add = pts[1:] if tail and pts[0] == tail[-1] else pts
            tail.extend(add)
        else:
            out.append({"level": level, "path": list(pts)})
    return out


def estimate(
    path: list[list[float]],
    duration_s: float,
    depart: _dt.datetime,
    settings: dict | None,
) -> list[dict]:
    """沿路径逐边按时段系数估算路况。

    边的中点按「已行驶时间占比」映射到预计通过时刻，因此跨高峰边界的
    长路线会出现颜色变化。相邻同级路段会合并。
    """
    if not path or len(path) < 2:
        return []
    cum = [0.0]
    for i in range(1, len(path)):
        cum.append(cum[-1] + geo.haversine_m(tuple(path[i - 1]), tuple(path[i])))
    total = cum[-1]
    if total <= 0 or duration_s <= 0:
        return []

    out: list[dict] = []
    for i in range(len(path) - 1):
        frac = ((cum[i] + cum[i + 1]) / 2.0) / total
        eta = depart + _dt.timedelta(seconds=duration_s * frac)
        level = level_from_factor(time_model.factor_at(eta, settings))
        if not out or out[-1]["level"] != level:
            out.append({"level": level, "path": [path[i], path[i + 1]]})
        else:
            out[-1]["path"].append(path[i + 1])
    return out


def for_route(
    route: dict,
    depart: _dt.datetime,
    settings: dict | None,
) -> tuple[list[dict], str]:
    """返回 (路况分段, 来源)。来源为 realtime 或 estimated。

    服务商只在「现在出发」时返回路况段（与耗时是否用实时策略无关），
    有则直接使用；否则按出发时刻的时段系数预估。
    """
    if route.get("traffic_segments"):
        merged = merge_segments(route["traffic_segments"])
        if merged:
            return merged, "realtime"
    # 轮渡等待发生在渡口，不摊到整条道路；路况着色按纯驾驶时长推进
    duration = route.get("duration_drive_s") or route.get("duration_s") or 0
    return estimate(route.get("path") or [], duration, depart, settings), "estimated"
