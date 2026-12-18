"""插入点代价等值线分析。

给定起终点 O、D，先规划直达最优路线，再取该路线的**距离缓冲区**（点到
路线折线距离 ≤ 半宽）作为「走廊」，在覆盖走廊的**规则网格**上采样候选
插入点 P（走廊外的节点不采样、不着色）；对每个 P 计算 O→P→D 的插入
行程，并与直达 O→D 对比，得到插入代价（额外路程 / 额外耗时 / 额外成本）。
在规则网格上跑 marching squares（外扩一圈低于 level 的虚拟环收口）得到
填色等值线环。

用规则网格而不是沿路线展开的变形网格：路线弯度大、走廊宽时变形网格会
自交折叠，等值线随之撕裂；规则网格 + 缓冲区归属判定对任意宽度和弯度
都成立。
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import math
from bisect import bisect_right

from sqlalchemy.orm import Session

from . import cost as cost_svc
from . import geo
from .contour import marching_squares_rect_closed
from .providers.base import BaseProvider
from .routing_service import route_scaled

# 采样密度档位：走廊内目标采样点数（每点需 2 次路径规划）
RESOLUTIONS: dict[str, int] = {
    "coarse": 40,     # 约80次
    "medium": 84,     # 约168次
    "fine": 144,      # 约288次
}
DEFAULT_CORRIDOR_RATIO = 0.35   # 横向半宽 / 路线长度
DEFAULT_MARGIN_RATIO = 0.18     # 沿轴两端各外扩的比例
MIN_HALF_WIDTH_M = 1500.0
GRID_DIM_CAP = 40               # 单边网格节点数上限

# 本地等距投影常数（米/度）
_M_PER_DEG_LAT = 110_540.0


def _depart_dt(depart_at: str | None) -> _dt.datetime:
    if not depart_at:
        return _dt.datetime.now()
    try:
        return _dt.datetime.fromisoformat(depart_at.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return _dt.datetime.now()


def _dedupe_path(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """去掉相距过近的重复点，避免零长度段影响弧长与切向。"""
    out: list[tuple[float, float]] = []
    for p in points:
        if not out or geo.haversine_m(out[-1], p) > 1.0:
            out.append(p)
    return out


def _axis_pts(
    o: tuple[float, float],
    d: tuple[float, float],
    path: list[list[float]],
    margin_ratio: float,
) -> tuple[list[tuple[float, float]], float, float]:
    """轴线 = [O] + 最优路线 + [D]，两端沿端部切向外扩 margin。

    返回 (扩展后轴线, 原始轴线长 m, 扩展后轴线长 m)。
    """
    pts = _dedupe_path([(o[0], o[1]), *[(p[0], p[1]) for p in path], (d[0], d[1])])
    if len(pts) < 2:
        raise ValueError("走廊轴线无效（起终点重合？）")
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + geo.haversine_m(a, b))
    total = cum[-1]
    margin_len = total * margin_ratio
    ext = list(pts)
    if margin_len > 0:
        head = geo.destination_point(pts[0], geo.bearing_deg(pts[0], pts[1]), -margin_len)
        tail = geo.destination_point(pts[-1], geo.bearing_deg(pts[-2], pts[-1]), margin_len)
        ext = [head, *pts, tail]
    return ext, total, cum[-1] + 2 * margin_len


class _LocalPlane:
    """以参考点为中心的等距投影（米），用于把经纬度网格变成规则方格。"""

    def __init__(self, center: tuple[float, float]):
        self.c = center
        self.coslat = math.cos(math.radians(center[1]))

    def fwd(self, p: tuple[float, float]) -> tuple[float, float]:
        return (
            (p[0] - self.c[0]) * self.coslat * _M_PER_DEG_LAT,
            (p[1] - self.c[1]) * _M_PER_DEG_LAT,
        )

    def inv(self, x: float, y: float) -> tuple[float, float]:
        return (
            self.c[0] + x / (self.coslat * _M_PER_DEG_LAT),
            self.c[1] + y / _M_PER_DEG_LAT,
        )


def _dist_to_axis(p: tuple[float, float], pts_m: list[tuple[float, float]]) -> float:
    """点到轴线折线的最短距离（米，投影平面）。"""
    best = float("inf")
    px, py = p
    for k in range(len(pts_m) - 1):
        ax, ay = pts_m[k]
        bx, by = pts_m[k + 1]
        dx, dy = bx - ax, by - ay
        norm = dx * dx + dy * dy
        t = 0.0 if norm == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / norm))
        cx, cy = ax + dx * t, ay + dy * t
        d2 = (px - cx) ** 2 + (py - cy) ** 2
        if d2 < best:
            best = d2
    return math.sqrt(best)


def _polyline_len_m(pts_m: list[tuple[float, float]]) -> float:
    total = 0.0
    for k in range(1, len(pts_m)):
        total += math.hypot(pts_m[k][0] - pts_m[k - 1][0], pts_m[k][1] - pts_m[k - 1][1])
    return total


def _build_corridor(
    o: tuple[float, float],
    d: tuple[float, float],
    path: list[list[float]],
    corridor_ratio: float,
    margin_ratio: float,
    target: int,
) -> dict:
    """构造距离缓冲走廊上的规则采样网格。

    返回 nodes（含 inside 标记）、positions 矩阵（rows×cols 全部节点
    经纬度）、rows/cols、half_w、route_len。
    """
    axis, route_len, _axis_ext = _axis_pts(o, d, path, margin_ratio)
    half_w = max(MIN_HALF_WIDTH_M, route_len * corridor_ratio)

    center = axis[len(axis) // 2]
    plane = _LocalPlane(center)
    axis_m = [plane.fwd(p) for p in axis]

    xs = [p[0] for p in axis_m]
    ys = [p[1] for p in axis_m]
    bx0, bx1 = min(xs) - half_w, max(xs) + half_w
    by0, by1 = min(ys) - half_w, max(ys) + half_w

    # 走廊面积 ≈ 轴长 × 2×半宽 + 端部圆帽；据此估网格密度使走廊内节点数 ≈ target
    buffer_area = _polyline_len_m(axis_m) * 2 * half_w + math.pi * half_w * half_w
    bbox_area = max(1.0, (bx1 - bx0) * (by1 - by0))
    frac = min(1.0, max(0.2, buffer_area / bbox_area))
    cell = math.sqrt(bbox_area / max(16, math.ceil(target / frac)))
    cols = min(GRID_DIM_CAP, max(2, math.ceil((bx1 - bx0) / cell)))
    rows = min(GRID_DIM_CAP, max(2, math.ceil((by1 - by0) / cell)))
    cell_x = (bx1 - bx0) / cols
    cell_y = (by1 - by0) / rows

    nodes: list[dict] = []
    positions: list[list[tuple[float, float]]] = []
    for j in range(rows):
        row_pos: list[tuple[float, float]] = []
        for i in range(cols):
            x = bx0 + (i + 0.5) * cell_x
            y = by0 + (j + 0.5) * cell_y
            lnglat = plane.inv(x, y)
            row_pos.append(lnglat)
            inside = _dist_to_axis((x, y), axis_m) <= half_w
            nodes.append({"i": i, "j": j, "lng": lnglat[0], "lat": lnglat[1], "inside": inside})
        positions.append(row_pos)
    return {
        "nodes": nodes,
        "positions": positions,
        "rows": rows,
        "cols": cols,
        "half_w": half_w,
        "route_len": route_len,
    }


def _impute_rect(matrix: list[list[float | None]]) -> list[list[float]]:
    """矩形网格缺损修补：用 4 邻域有效值平均，仍无则退化为整体均值。"""
    rows = len(matrix)
    cols = len(matrix[0]) if rows else 0
    valid = [v for row in matrix for v in row if v is not None]
    fallback = sum(valid) / len(valid) if valid else 0.0
    out: list[list[float]] = [[0.0] * cols for _ in range(rows)]
    for j in range(rows):
        for i in range(cols):
            v = matrix[j][i]
            if v is not None:
                out[j][i] = float(v)
                continue
            neigh = []
            for dj, di in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                jj, ii = j + dj, i + di
                if 0 <= jj < rows and 0 <= ii < cols and matrix[jj][ii] is not None:
                    neigh.append(float(matrix[jj][ii]))
            out[j][i] = sum(neigh) / len(neigh) if neigh else fallback
    return out


def _robust_range(values: list[list[float]]) -> tuple[float, float]:
    """稳健的值域（用分位数抑制远处离群点把色带压平）。"""
    flat = sorted(v for row in values for v in row)
    if not flat:
        return 0.0, 1.0
    lo = flat[int(0.05 * (len(flat) - 1))]
    hi = flat[int(0.95 * (len(flat) - 1))]
    if hi - lo < 1e-9:
        hi = lo + 1.0
    return lo, hi


def _auto_levels(lo: float, hi: float) -> list[float]:
    """在稳健区间内取 4 条等值线（分层设色共 5 档）。"""
    if hi - lo < 1e-9:
        return []
    return [round(lo + (hi - lo) * f, 2) for f in (0.2, 0.4, 0.6, 0.8)]


def _build_matrices(samples: list[dict], rows: int, cols: int, key: str) -> list[list[float | None]]:
    matrix: list[list[float | None]] = [[None] * cols for _ in range(rows)]
    for s in samples:
        if s.get("ok"):
            matrix[s["j"]][s["i"]] = s.get(key)
    return matrix


def _cr(p0: float, p1: float, p2: float, p3: float, t: float) -> float:
    """Catmull-Rom 三次插值（C1 连续，消除双线性网格边的等值线折角）。"""
    return p1 + 0.5 * t * (
        p2 - p0 + t * (2 * p0 - 5 * p1 + 4 * p2 - p3 + t * (3 * (p1 - p2) + p3 - p2))
    )


def _upsample_rect(
    values: list[list[float]],
    positions: list[list[tuple[float, float]]],
    factor: int,
) -> tuple[list[list[float]], list[list[tuple[float, float]]]]:
    """加密矩形网格：值用 Catmull-Rom 三次插值，经纬度保持双线性。"""
    rows = len(values)
    cols = len(values[0]) if rows else 0
    if rows < 2 or cols < 2:
        return values, positions
    new_rows = (rows - 1) * factor + 1
    new_cols = (cols - 1) * factor + 1

    def at_v(j: int, i: int) -> float:
        return values[min(rows - 1, max(0, j))][min(cols - 1, max(0, i))]

    out_v: list[list[float]] = []
    out_p: list[list[tuple[float, float]]] = []
    for jj in range(new_rows):
        fj = jj / factor
        j0 = min(rows - 1, int(fj))
        wj = fj - j0
        vrow: list[float] = []
        prow: list[tuple[float, float]] = []
        for ii in range(new_cols):
            fi = ii / factor
            i0 = min(cols - 1, int(fi))
            wi = fi - i0
            col_vals = [
                _cr(at_v(jm, i0 - 1), at_v(jm, i0), at_v(jm, i0 + 1), at_v(jm, i0 + 2), wi)
                for jm in (j0 - 1, j0, j0 + 1, j0 + 2)
            ]
            vrow.append(_cr(col_vals[0], col_vals[1], col_vals[2], col_vals[3], wj))
            j1 = min(rows - 1, j0 + 1)
            i1 = min(cols - 1, i0 + 1)
            w00 = (1 - wi) * (1 - wj)
            w01 = wi * (1 - wj)
            w10 = (1 - wi) * wj
            w11 = wi * wj
            p00, p01 = positions[j0][i0], positions[j0][i1]
            p10, p11 = positions[j1][i0], positions[j1][i1]
            lng = p00[0] * w00 + p01[0] * w01 + p10[0] * w10 + p11[0] * w11
            lat = p00[1] * w00 + p01[1] * w01 + p10[1] * w10 + p11[1] * w11
            prow.append((lng, lat))
        out_v.append(vrow)
        out_p.append(prow)
    return out_v, out_p


def _smooth_dense_grid(values: list[list[float]], passes: int = 2) -> list[list[float]]:
    """密网格轻量二项式平滑，抑制稀疏采样插值的过冲毛刺。

    采样点在真实路网上天然带噪声，Catmull-Rom 会在噪声间来回过冲，
    把等值线撕成锯齿；两轮轻度平滑只削毛刺，不动整体形状。
    """
    out = values
    for _ in range(passes):
        rows = len(out)
        cols = len(out[0]) if rows else 0
        if rows < 3 or cols < 3:
            return out
        nxt = [[0.0] * cols for _ in range(rows)]
        for j in range(rows):
            for i in range(cols):
                acc = 0.0
                wsum = 0.0
                for dj in (-1, 0, 1):
                    wj = 1.0 if dj == 0 else 2.0
                    for di in (-1, 0, 1):
                        wi = 1.0 if di == 0 else 2.0
                        jj, ii = min(rows - 1, max(0, j + dj)), min(cols - 1, max(0, i + di))
                        acc += out[jj][ii] * wi * wj
                        wsum += wi * wj
                nxt[j][i] = acc / wsum
        out = nxt
    return out


def _smooth_factor(rows: int, cols: int) -> int:
    """按网格跨度自适应加密倍数，使较长方向约 140 段（对齐可达性的密度）。"""
    span = max(rows, cols) - 1
    if span <= 0:
        return 2
    return max(2, min(18, round(140 / span)))


def _point_in_ring(pt: tuple[float, float], ring: list[list[float]]) -> bool:
    """射线法：点是否在环内。"""
    inside = False
    n = len(ring)
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[i - 1]
        if (yi > pt[1]) != (yj > pt[1]) and pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi:
            inside = not inside
    return inside


def _sample_nearest(pt: tuple[float, float], values: list[list[float]], positions: list[list[tuple[float, float]]]) -> float:
    """取离 pt 最近的密网格节点值（密网格间距远小于环的尺度，就近采样足够）。"""
    best_v = 0.0
    best_d = float("inf")
    for j, row in enumerate(positions):
        for i, p in enumerate(row):
            d = (p[0] - pt[0]) ** 2 + (p[1] - pt[1]) ** 2
            if d < best_d:
                best_d = d
                best_v = values[j][i]
    return best_v


def _ring_side(
    ring: list[list[float]],
    values: list[list[float]],
    positions: list[list[tuple[float, float]]],
    level: float,
) -> str:
    """环内侧是高值区（high）还是低值区（low）。

    取环内代表点就近采样平滑场：质心优先，形状怪异（质心落在环外）时
    依次退化为顶点均值、质心-顶点连线中点。
    """
    n = len(ring)
    area2 = sx = sy = 0.0
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[i - 1]
        cross = x1 * y2 - x2 * y1
        area2 += cross
        sx += (x1 + x2) * cross
        sy += (y1 + y2) * cross
    centroid = (sx / (3 * area2), sy / (3 * area2)) if abs(area2) > 1e-18 else ring[0]
    vx = sum(p[0] for p in ring) / n
    vy = sum(p[1] for p in ring) / n
    candidates = [centroid, (vx, vy)]
    step = max(1, n // 8)
    candidates.extend(((centroid[0] + ring[k][0]) / 2, (centroid[1] + ring[k][1]) / 2) for k in range(0, n, step))
    for pt in candidates:
        if _point_in_ring(pt, ring):
            return "high" if _sample_nearest(pt, values, positions) >= level else "low"
    return "high"


def _extract_contours(
    grid: list[list[float]],
    positions: list[list[tuple[float, float]]],
    levels: list[float],
    eps: float,
    inside_mask: list[list[bool]] | None = None,
) -> list[dict]:
    """给定档位（升序，原始单位）在加密网格上提取闭合等值线环。

    每个环标注 side：内侧为高值区（high）还是低值区（low）。
    平滑后的场在走廊边界值断崖附近会出现嵌套违例环，纯几何嵌套无法
    可靠判定环的角色，用场值采样直接定侧。

    inside_mask：哪些网格节点在走廊内（有真实采样）。走廊外是人为的
    低值 padding——若不处理，「加密 + 平滑」会把悬崖抹开，边界内侧
    出现一条假低值带（读数和色带都失真）。做法：插值前把走廊外格子
    先替换成最近走廊内值（悬崖不再向内拖拽），平滑后再把走廊外重置
    回 padding（色带止于数据边缘，各档沿边界收口）。
    """
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    work = [row[:] for row in grid]
    pad: float | None = None
    if inside_mask is not None and rows and cols:
        inside_vals = [grid[j][i] for j in range(rows) for i in range(cols) if inside_mask[j][i]]
        if inside_vals:
            pad = min(inside_vals) - 1.0
            # 多源 BFS：走廊外格子取最近走廊内格子的值，替代 padding 参与插值
            from collections import deque

            dist = [[None] * cols for _ in range(rows)]
            queue: deque[tuple[int, int]] = deque()
            for j in range(rows):
                for i in range(cols):
                    if inside_mask[j][i]:
                        dist[j][i] = 0
                        queue.append((j, i))
            while queue:
                j, i = queue.popleft()
                for dj, di in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    jj, ii = j + dj, i + di
                    if 0 <= jj < rows and 0 <= ii < cols and dist[jj][ii] is None:
                        dist[jj][ii] = dist[j][i] + 1
                        work[jj][ii] = work[j][i]
                        queue.append((jj, ii))

    factor = _smooth_factor(rows, len(work[0]) if rows else 0)
    smooth_v, smooth_p = _upsample_rect(work, positions, factor)
    smooth_v = _smooth_dense_grid(smooth_v)
    if pad is not None:
        # 平滑后把走廊外密网格重置回 padding，悬崖保持锐利
        for jj in range(len(smooth_v)):
            j0 = min(rows - 1, jj // factor)
            for ii in range(len(smooth_v[jj])):
                i0 = min(cols - 1, ii // factor)
                if not inside_mask[j0][i0]:
                    smooth_v[jj][ii] = pad
    items = []
    for lv in sorted(levels):
        # level 微移避开网格节点值（节点值恰等于 level 时分段退化）
        rings = marching_squares_rect_closed(smooth_v, smooth_p, lv + eps)
        if rings:
            sides = [_ring_side(r, smooth_v, smooth_p, lv) for r in rings]
            items.append({"level": lv, "rings": rings, "sides": sides})
    return items


def _apply_contours(result: dict, levels_map: dict[str, list[float]] | None = None) -> None:
    """按显式档位（缺省沿用 params.levels）重建 result 内全部指标的等值线。"""
    grid_data = result["grid"]
    positions = [[(p[0], p[1]) for p in row] for row in grid_data["positions"]]
    rows = len(positions)
    cols = len(positions[0]) if rows else 0
    # 走廊内 = 有有效采样的节点；走廊外是 padding，不参与等值线生成
    inside_mask = [[False] * cols for _ in range(rows)]
    for s in result.get("samples", []):
        if s.get("ok") and 0 <= s["j"] < rows and 0 <= s["i"] < cols:
            inside_mask[s["j"]][s["i"]] = True
    levels_map = levels_map or {}
    for metric in ("distance", "time", "cost"):
        lo, hi = result["params"]["color_range"][metric]
        eps = max(abs(hi - lo) * 1e-6, 1e-9)
        explicit = [float(x) for x in (levels_map.get(metric) or []) if float(x) > 0]
        levels = sorted(set(explicit)) or result["params"]["levels"].get(metric) or _auto_levels(lo, hi)
        result["params"]["levels"][metric] = [float(x) for x in levels]
        result["contours"][f"{metric}_contours"] = _extract_contours(
            grid_data["delta"][metric], positions, levels, eps, inside_mask
        )


def rebuild_contours(result: dict, levels_map: dict[str, list[float]] | None = None) -> None:
    """按新阈值从已存网格重建等值线（零 API 成本，供 /recontour 使用）。"""
    result.setdefault("params", {}).setdefault("levels", {})
    result.setdefault("contours", {})
    _apply_contours(result, levels_map)


async def run_insert_contour(
    provider: BaseProvider,
    db: Session | None,
    origin: dict,
    dest: dict,
    depart_at: str | None,
    settings: dict | None,
    policy: str = "time",
    resolution: str = "medium",
    corridor_ratio: float | None = None,
    margin_ratio: float | None = None,
    avoid_tolls: bool = False,
    avoid_ferry: bool = False,
    avoid_highway: bool = False,
    progress_cb=None,
) -> dict:
    """在最优路线的距离缓冲走廊内按规则网格采样候选插入点，返回插入代价网格与等值线。"""
    o = (origin["lng"], origin["lat"])
    d = (dest["lng"], dest["lat"])
    target = RESOLUTIONS.get(resolution, RESOLUTIONS["medium"])
    corr = DEFAULT_CORRIDOR_RATIO if corridor_ratio is None else max(0.05, float(corridor_ratio))
    marg = DEFAULT_MARGIN_RATIO if margin_ratio is None else max(0.0, float(margin_ratio))

    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))

    # 直达基线
    baseline = await route_scaled(
        provider, o, d, policy=policy, depart_at=depart_at, settings=settings,
        avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
        db=db, limiter=limiter,
    )
    base_distance = int(baseline["distance_m"])
    base_duration = int(baseline["duration_s"])
    base_cost = round(cost_svc.route_cost_yuan(baseline, settings), 2)

    corridor = _build_corridor(o, d, baseline.get("path") or [], corr, marg, target)
    nodes = [n for n in corridor["nodes"] if n["inside"]]
    positions = corridor["positions"]
    rows, cols = corridor["rows"], corridor["cols"]
    total = len(nodes)
    if total == 0:
        raise RuntimeError("走廊内没有可用采样点，请检查起终点")

    done = 0

    async def _one(node: dict) -> dict:
        nonlocal done
        item = {**node, "ok": False,
                "inserted_distance_m": None, "inserted_duration_s": None, "inserted_cost_yuan": None,
                "delta_distance_m": None, "delta_duration_s": None, "delta_cost_yuan": None,
                "error": None}
        try:
            p = (node["lng"], node["lat"])
            leg1 = await route_scaled(
                provider, o, p, policy=policy, depart_at=depart_at, settings=settings,
                avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
                db=db, limiter=limiter,
            )
            leg2 = await route_scaled(
                provider, p, d, policy=policy, depart_at=depart_at, settings=settings,
                avoid_tolls=avoid_tolls, avoid_ferry=avoid_ferry, avoid_highway=avoid_highway,
                db=db, limiter=limiter,
            )
            dist = int(leg1["distance_m"] + leg2["distance_m"])
            dur = int(leg1["duration_s"] + leg2["duration_s"])
            cost = round(
                cost_svc.route_cost_yuan(leg1, settings) + cost_svc.route_cost_yuan(leg2, settings), 2
            )
            item.update({
                "ok": True,
                "inserted_distance_m": dist,
                "inserted_duration_s": dur,
                "inserted_cost_yuan": cost,
                "delta_distance_m": dist - base_distance,
                "delta_duration_s": dur - base_duration,
                "delta_cost_yuan": round(cost - base_cost, 2),
            })
        except Exception as exc:  # 单点失败不中断整体
            item["error"] = str(exc)[:200]
        done += 1
        if progress_cb:
            progress_cb(done / total)
        return item

    samples = await asyncio.gather(*[_one(n) for n in nodes])
    ok_rate = sum(1 for s in samples if s["ok"]) / total if total else 0.0
    if ok_rate < 0.4:
        raise RuntimeError(f"采样失败率过高（{(1 - ok_rate):.0%} 失败），请检查服务商配置或稍后重试")

    inside_map = {(n["j"], n["i"]): n["inside"] for n in corridor["nodes"]}
    grids: dict[str, list[list[float]]] = {}
    ranges: dict[str, tuple[float, float]] = {}
    for m, key in (("distance", "delta_distance_m"), ("time", "delta_duration_s"), ("cost", "delta_cost_yuan")):
        filled = _impute_rect(_build_matrices(samples, rows, cols, key))
        inside_vals = sorted(filled[j][i] for (j, i), ins in inside_map.items() if ins)
        # 走廊外节点填「低于一切档位」的占位值：等值线自然沿走廊边界收口、外部不着色
        pad = (inside_vals[0] if inside_vals else 0.0) - 1.0
        for (j, i), ins in inside_map.items():
            if not ins:
                filled[j][i] = pad
        grids[m] = filled
        ranges[m] = _robust_range([[v] for v in inside_vals])

    result = {
        "origin": {**origin, "lng": o[0], "lat": o[1]},
        "dest": {**dest, "lng": d[0], "lat": d[1]},
        "baseline": {
            "distance_m": base_distance,
            "duration_s": base_duration,
            "cost_yuan": base_cost,
            "toll_yuan": baseline.get("toll_yuan"),
            "path": baseline.get("path") or [],
        },
        "params": {
            "policy": policy,
            "resolution": resolution,
            "grid_rows": rows,
            "grid_cols": cols,
            "sample_count": total,
            "half_w_m": round(corridor["half_w"], 1),
            "corridor_ratio": corr,
            "margin_ratio": marg,
            "route_length_m": round(corridor["route_len"], 1),
            "depart_at": depart_at,
            "realtime": bool(baseline.get("realtime")),
            "levels": {},
            "color_range": {m: [round(ranges[m][0], 3), round(ranges[m][1], 3)] for m in grids},
        },
        "grid": {
            # positions[j][i] = [lng, lat]，规则网格；走廊外节点值为占位低值
            "positions": [[[pt[0], pt[1]] for pt in row] for row in positions],
            "delta": {m: grids[m] for m in grids},
            "inserted": {
                m: _impute_rect(_build_matrices(samples, rows, cols, k))
                for m, k in (("distance", "inserted_distance_m"),
                             ("time", "inserted_duration_s"),
                             ("cost", "inserted_cost_yuan"))
            },
        },
        "contours": {},
        "samples": samples,
        "ok_rate": round(ok_rate, 3),
        "provider": provider.id,
    }
    _apply_contours(result)
    return result
