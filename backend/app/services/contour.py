"""Marching Squares 等值线提取。

针对极坐标网格（角度方向周期环绕、半径方向有限）做了两点处理：
1. 外圈向外补一行「虚拟环」：位置按等半径步长外推，值按径向自然外推。
   不做「压到 level 以下」的钳制——否则每一档阈值都会在采样半径处
   凭空多出一圈整圆，多层叠加后既盖住地图又失去颜色区分。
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


def _simplify(points: list[_Point], tol_deg: float = 1e-4) -> list[_Point]:
    """Douglas-Peucker 简化（环形点列，首尾相同）。

    容差取 ~11m：此前的 3e-4（~33m）恰好等于大半径处 2.5° 弦的弓高，
    会把加密后的点重新合并成长直线段。
    """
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

    # 补一圈虚拟外环：位置与数值都按径向步长自然外推，
    # 不在采样边界上凭空制造 level 穿越（避免每档阈值多出一圈伪轮廓）
    v_pad: list[float] = []
    p_pad: list[_Point] = []
    last_r = rows - 1
    prev_r = max(0, rows - 2)
    for i in range(cols):
        v_last, v_prev = values[last_r][i], values[prev_r][i]
        v_pad.append(v_last + (v_last - v_prev))
        p_last, p_prev = positions[last_r][i], positions[prev_r][i]
        p_pad.append((p_last[0] + (p_last[0] - p_prev[0]), p_last[1] + (p_last[1] - p_prev[1])))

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


def _edge_point(p1: _Point, v1: float, p2: _Point, v2: float, level: float) -> tuple[_Point, float]:
    if v2 == v1:
        t = 0.5
    else:
        t = min(1.0, max(0.0, (level - v1) / (v2 - v1)))
    return _lerp(p1, p2, t), t


def _chain_closed(edges: list[list[_Point]]) -> list[list[_Point]]:
    """把多段折线边串接成闭合环（每节点度数应为 2）。

    度数异常导致的开放链用首尾直线弦兜底闭合（仅影响极个别退化网格点）。
    """
    adj: dict[tuple[float, float], list[tuple[int, bool]]] = defaultdict(list)
    for idx, pts in enumerate(edges):
        adj[_key(pts[0])].append((idx, False))   # False：从 pts[0] 端接入，正向走
        adj[_key(pts[-1])].append((idx, True))   # True：从 pts[-1] 端接入，反向走

    used = [False] * len(edges)
    loops: list[list[_Point]] = []
    for start in range(len(edges)):
        if used[start]:
            continue
        used[start] = True
        loop = list(edges[start])
        head = _key(loop[0])
        cur = _key(loop[-1])
        while cur != head:
            nxt = None
            for eidx, rev in adj[cur]:
                if not used[eidx]:
                    nxt = (eidx, rev)
                    break
            if nxt is None:
                break  # 开放链：直线弦兜底闭合
            eidx, rev = nxt
            used[eidx] = True
            seg = list(edges[eidx])
            if rev:
                seg.reverse()
            loop.extend(seg[1:])
            cur = _key(loop[-1])
        loop.append(loop[0])
        if len(loop) >= 4:
            loops.append(loop)
    return loops


def marching_squares_rect_closed(
    values: list[list[float]],
    positions: list[list[_Point]],
    level: float,
) -> list[list[_Point]]:
    """矩形网格上的 marching squares，环在网格边界处沿边界自然收口。

    做法与 :func:`marching_squares` 同源：向外补一圈「值恒低于 level、
    位置与边界节点重合」的虚拟环，于是任何跨越采样边界的等值线都会
    在虚拟环内沿边界走线自然闭合，无需专门的边界拼接逻辑。
    产生的环直接可用作填色多边形（外环/内环由调用方按嵌套关系判定）。
    """
    rows = len(values)
    cols = len(values[0]) if rows else 0
    if rows < 2 or cols < 2:
        return []
    pad = min(min(row) for row in values) - 1.0

    # 外扩一圈：值恒为 pad；位置与最近的真实边界节点重合
    # （交点插值落在重复位置上即边界节点本身，环严格贴合采样范围）
    gv: list[list[float]] = []
    gp: list[list[_Point]] = []
    for j in range(rows + 2):
        rowv: list[float] = []
        rowp: list[_Point] = []
        for i in range(cols + 2):
            jj, ii = min(max(j - 1, 0), rows - 1), min(max(i - 1, 0), cols - 1)
            inside = 0 <= j - 1 < rows and 0 <= i - 1 < cols
            rowv.append(values[j - 1][i - 1] if inside else pad)
            rowp.append(positions[jj][ii])
        gv.append(rowv)
        gp.append(rowp)

    segments: list[tuple[_Point, _Point]] = []
    pr, pc = rows + 2, cols + 2
    for j in range(pr - 1):
        for i in range(pc - 1):
            v_tl, v_tr = gv[j][i], gv[j][i + 1]
            v_bl, v_br = gv[j + 1][i], gv[j + 1][i + 1]
            idx_tl = v_tl >= level
            idx_tr = v_tr >= level
            idx_bl = v_bl >= level
            idx_br = v_br >= level
            case = idx_tl * 8 + idx_tr * 4 + idx_br * 2 + idx_bl * 1
            if case in (0, 15):
                continue

            top = _edge_point(gp[j][i], v_tl, gp[j][i + 1], v_tr, level)[0]
            right = _edge_point(gp[j][i + 1], v_tr, gp[j + 1][i + 1], v_br, level)[0]
            bottom = _edge_point(gp[j + 1][i], v_bl, gp[j + 1][i + 1], v_br, level)[0]
            left = _edge_point(gp[j][i], v_tl, gp[j + 1][i], v_bl, level)[0]

            if case in (1, 14):
                segments.append((left, bottom))
            elif case in (2, 13):
                segments.append((bottom, right))
            elif case in (3, 12):
                segments.append((left, right))
            elif case in (4, 11):
                segments.append((top, right))
            elif case in (6, 9):
                segments.append((top, bottom))
            elif case in (7, 8):
                segments.append((left, top))
            elif case == 5:
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((left, top))
                    segments.append((bottom, right))
                else:
                    segments.append((left, bottom))
                    segments.append((top, right))
            elif case == 10:
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((top, right))
                    segments.append((left, bottom))
                else:
                    segments.append((left, top))
                    segments.append((bottom, right))

    # 虚拟环内的退化段（两端同点）不参与串接
    edges = [[a, b] for a, b in segments if _key(a) != _key(b)]
    loops = _chain_closed(edges)
    return [_simplify(loop) for loop in loops if len(loop) >= 4]


def marching_squares_rect(
    values: list[list[float]],
    positions: list[list[_Point]],
    level: float,
) -> list[list[_Point]]:
    """矩形（非周期）网格上的 marching squares 等值线。

    values[j][i] / positions[j][i]：j=行，i=列，均为有限网格（不环绕、不外推）。
    用于「起终点走廊」这类笛卡尔采样网格。返回若干环（经纬度点列）；
    落在网格边界上的开曲线会被首尾相连成闭合环（沿采样边界收口）。
    """
    rows = len(values)
    cols = len(values[0]) if rows else 0
    if rows < 2 or cols < 2:
        return []

    segments: list[tuple[_Point, _Point]] = []
    for j in range(rows - 1):
        for i in range(cols - 1):
            v_tl, v_tr = values[j][i], values[j][i + 1]
            v_bl, v_br = values[j + 1][i], values[j + 1][i + 1]
            p_tl, p_tr = positions[j][i], positions[j][i + 1]
            p_bl, p_br = positions[j + 1][i], positions[j + 1][i + 1]

            idx_tl = v_tl >= level
            idx_tr = v_tr >= level
            idx_bl = v_bl >= level
            idx_br = v_br >= level
            case = idx_tl * 8 + idx_tr * 4 + idx_br * 2 + idx_bl * 1
            if case in (0, 15):
                continue

            top = _edge_point(p_tl, v_tl, p_tr, v_tr, level)[0]
            right = _edge_point(p_tr, v_tr, p_br, v_br, level)[0]
            bottom = _edge_point(p_bl, v_bl, p_br, v_br, level)[0]
            left = _edge_point(p_tl, v_tl, p_bl, v_bl, level)[0]

            if case in (1, 14):
                segments.append((left, bottom))
            elif case in (2, 13):
                segments.append((bottom, right))
            elif case in (3, 12):
                segments.append((left, right))
            elif case in (4, 11):
                segments.append((top, right))
            elif case in (6, 9):
                segments.append((top, bottom))
            elif case in (7, 8):
                segments.append((left, top))
            elif case == 5:
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((left, top))
                    segments.append((bottom, right))
                else:
                    segments.append((left, bottom))
                    segments.append((top, right))
            elif case == 10:
                center = (v_tl + v_tr + v_bl + v_br) / 4
                if center >= level:
                    segments.append((top, right))
                    segments.append((left, bottom))
                else:
                    segments.append((left, top))
                    segments.append((bottom, right))

    loops = _chain_loops(segments)
    return [_simplify(loop) for loop in loops if len(loop) >= 4]
