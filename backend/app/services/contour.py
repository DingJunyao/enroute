"""Marching Squares 等值线提取。

针对极坐标网格（角度方向周期环绕、半径方向有限）做了两点处理：
1. 外圈向外补一圈「虚拟环」，值取自然外推与 level×0.9 的较小者，
   使任意等值线必然在网格内部闭合（相当于把等时圈裁剪在采样半径附近）；
2. 角度方向按周期处理（i±1 取模）。
"""
from __future__ import annotations

from collections import defaultdict

_Point = tuple[float, float]


def _lerp(a: _Point, b: _Point, t: float) -> _Point:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _key(p: _Point) -> tuple[float, float]:
    return (round(p[0], 7), round(p[1], 7))


def _chain_loops(segments: list[tuple[_Point, _Point]]) -> list[list[_Point]]:
    """把线段串接成闭合环。"""
    adj: dict[tuple[float, float], list[tuple[int, _Point]]] = defaultdict(list)
    for idx, (a, b) in enumerate(segments):
        adj[_key(a)].append((idx, b))
        adj[_key(b)].append((idx, a))

    used = [False] * len(segments)
    loops: list[list[_Point]] = []
    for start_idx in range(len(segments)):
        if used[start_idx]:
            continue
        used[start_idx] = True
        a, b = segments[start_idx]
        loop = [a, b]
        cur = _key(b)
        while cur != _key(a):
            nxt = None
            for sidx, other in adj[cur]:
                if not used[sidx]:
                    nxt = (sidx, other)
                    break
            if nxt is None:
                break  # 开放链（理论上补环后不应出现）
            used[nxt[0]] = True
            loop.append(nxt[1])
            cur = _key(nxt[1])
        if _key(loop[0]) != _key(loop[-1]):
            loop.append(loop[0])
        if len(loop) >= 4:
            loops.append(loop)
    return loops


def _simplify(points: list[_Point], tol_deg: float = 3e-4) -> list[_Point]:
    """Douglas-Peucker 简化（环形点列，首尾相同）。"""
    if len(points) <= 5:
        return points

    def dp(pts: list[_Point]) -> list[_Point]:
        if len(pts) < 3:
            return pts
        (x1, y1), (x2, y2) = pts[0], pts[-1]
        dx, dy = x2 - x1, y2 - y1
        norm = (dx * dx + dy * dy) ** 0.5
        dmax, imax = -1.0, 0
        for i in range(1, len(pts) - 1):
            if norm == 0:
                d = ((pts[i][0] - x1) ** 2 + (pts[i][1] - y1) ** 2) ** 0.5
            else:
                d = abs(dy * (pts[i][0] - x1) - dx * (pts[i][1] - y1)) / norm
            if d > dmax:
                dmax, imax = d, i
        if dmax > tol_deg:
            left = dp(pts[: imax + 1])
            right = dp(pts[imax:])
            return left[:-1] + right
        return [pts[0], pts[-1]]

    body = dp(points[:-1])
    return body + [body[0]]


def marching_squares(values: list[list[float]], positions: list[list[_Point]], level: float) -> list[list[_Point]]:
    """从网格提取 level 等值线。

    values[j][i]：j=半径行号（0=起点），i=角度列号（周期环绕）。
    positions[j][i]：对应经纬度。
    返回若干闭合环（经纬度点列）。
    """
    rows = len(values)
    cols = len(values[0]) if rows else 0
    if rows < 2 or cols < 3:
        return []

    # 补一圈虚拟外环，保证等值线闭合
    v_pad: list[float] = []
    p_pad: list[_Point] = []
    last_r = rows - 1
    prev_r = max(0, rows - 2)
    for i in range(cols):
        v_last, v_prev = values[last_r][i], values[prev_r][i]
        extrapolated = v_last + (v_last - v_prev) * 0.5
        v_pad.append(min(extrapolated, level * 0.9))
        p_pad.append(positions[last_r][i])  # 位置近似沿用外环（半径差约 5%）

    grid_v = values + [v_pad]
    grid_p = positions + [p_pad]
    n_rows = rows + 1

    eps = max(abs(level) * 1e-6, 1e-9)
    segments: list[tuple[_Point, _Point]] = []

    def edge_point(j1: int, i1: int, j2: int, i2: int) -> _Point:
        v1, v2 = grid_v[j1][i1], grid_v[j2][i2]
        if v2 == v1:
            t = 0.5
        else:
            t = min(1.0, max(0.0, (level - v1) / (v2 - v1)))
        return _lerp(grid_p[j1][i1], grid_p[j2][i2], t)

    def corner(j: int, i: int) -> tuple[float, _Point]:
        return grid_v[j][i], grid_p[j][i]

    for j in range(n_rows - 1):
        for i in range(cols):
            i2 = (i + 1) % cols
            v_tl, p_tl = corner(j, i)
            v_tr, p_tr = corner(j, i2)
            v_bl, p_bl = corner(j + 1, i)
            v_br, p_br = corner(j + 1, i2)

            idx_tl = v_tl >= level
            idx_tr = v_tr >= level
            idx_bl = v_bl >= level
            idx_br = v_br >= level
            case = idx_tl * 8 + idx_tr * 4 + idx_br * 2 + idx_bl * 1
            if case in (0, 15):
                continue

            # 四条边的交点（按需计算）
            top = edge_point(j, i, j, i2)          # tl-tr
            right = edge_point(j, i2, j + 1, i2)   # tr-br
            bottom = edge_point(j + 1, i, j + 1, i2)  # bl-br
            left = edge_point(j, i, j + 1, i)      # tl-bl

            if case in (1, 14):      # 只有 bl
                segments.append((left, bottom))
            elif case in (2, 13):    # 只有 br
                segments.append((bottom, right))
            elif case in (3, 12):    # bl+br
                segments.append((left, right))
            elif case in (4, 11):    # 只有 tr
                segments.append((top, right))
            elif case in (6, 9):     # tr+br
                segments.append((top, bottom))
            elif case in (7, 8):     # tl+tr+br 或 tl
                segments.append((left, top))
            elif case == 5:          # 鞍点 tl+br
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((left, top))
                    segments.append((bottom, right))
                else:
                    segments.append((left, bottom))
                    segments.append((top, right))
            elif case == 10:         # 鞍点 tr+bl
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((top, right))
                    segments.append((left, bottom))
                else:
                    segments.append((left, top))
                    segments.append((bottom, right))

    loops = _chain_loops(segments)
    return [_simplify(loop) for loop in loops if len(loop) >= 4]
