"""插入点代价等值线：走廊网格几何、代价场与等值线输出。"""
import asyncio
import math

from app.services import geo
from app.services.contour import marching_squares_rect_closed
from app.services.insert_contour import (
    MIN_HALF_WIDTH_M,
    _axis_pts,
    RESOLUTIONS,
    rebuild_contours,
    run_insert_contour,
)
from app.services.providers.mock import MockProvider

ORIGIN = {"name": "起点", "lng": 116.40, "lat": 39.90}
DEST = {"name": "终点", "lng": 116.55, "lat": 39.95}


def _dist_to_polyline(pt, path):
    """平面近似（米）点到折线的最短距离。"""
    cos = math.cos(math.radians(pt[1]))
    px, py = pt[0] * cos, pt[1]

    def seg_d(a, b):
        ax, ay = a[0] * cos, a[1]
        bx, by = b[0] * cos, b[1]
        dx, dy = bx - ax, by - ay
        norm = dx * dx + dy * dy
        t = 0.0 if norm == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / norm))
        cx, cy = ax + dx * t, ay + dy * t
        return math.hypot(px - cx, py - cy) * 111320.0

    return min(seg_d(a, b) for a, b in zip(path, path[1:]))


def point_in_ring(pt, ring):
    """射线法：点是否在环内（pt/ring 均为 (lng, lat)）。"""
    inside = False
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[i - 1]
        if (yi > pt[1]) != (yj > pt[1]) and pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi:
            inside = not inside
    return inside


def test_insert_contour_grid_and_deltas():
    res = asyncio.run(
        run_insert_contour(
            MockProvider(), None, ORIGIN, DEST, None, None,
            policy="time", resolution="coarse",
        )
    )
    target = RESOLUTIONS["coarse"]
    assert res["provider"] == "mock"
    assert res["ok_rate"] == 1.0
    # 规则网格覆盖走廊外接框，走廊内节点才采样；数量围绕目标值浮动
    assert 0.5 * target <= len(res["samples"]) <= 1.6 * target
    assert res["params"]["sample_count"] == len(res["samples"])

    positions = res["grid"]["positions"]
    rows, cols = res["params"]["grid_rows"], res["params"]["grid_cols"]
    assert len(positions) == rows and len(positions[0]) == cols
    delta = res["grid"]["delta"]
    for metric in ("distance", "time", "cost"):
        grid = delta[metric]
        assert len(grid) == rows and len(grid[0]) == cols
        for row in grid:
            assert all(isinstance(v, (int, float)) for v in row)

    path = res["baseline"]["path"]
    assert len(path) > 1
    # 靠近最优路线的采样点额外耗时应低于远离的采样点
    by_dist = sorted(res["samples"], key=lambda s: _dist_to_polyline((s["lng"], s["lat"]), path))
    near = by_dist[len(by_dist) // 5]["delta_duration_s"]
    far = by_dist[-1]["delta_duration_s"]
    assert near <= far
    assert res["baseline"]["distance_m"] > 0
    # 等值线档位在稳健区间内单调递增
    for metric in ("distance", "time", "cost"):
        levels = res["params"]["levels"][metric]
        assert levels == sorted(levels)


def test_insert_contour_samples_in_buffer():
    """所有采样点必须落在最优路线的距离缓冲区（含端部外扩段）内。"""
    res = asyncio.run(
        run_insert_contour(
            MockProvider(), None, ORIGIN, DEST, None, None,
            policy="time", resolution="coarse",
        )
    )
    half_w = res["params"]["half_w_m"]
    assert half_w >= MIN_HALF_WIDTH_M
    o = (res["origin"]["lng"], res["origin"]["lat"])
    d = (res["dest"]["lng"], res["dest"]["lat"])
    # 与后端一致：量到「端部沿切向外扩 margin」的扩展轴线上
    axis, _route_len, _ext = _axis_pts(o, d, res["baseline"]["path"], res["params"]["margin_ratio"])
    for s in res["samples"]:
        dd = _dist_to_polyline((s["lng"], s["lat"]), axis)
        assert dd <= half_w * 1.02, (s["lng"], s["lat"], dd, half_w)
    # 走廊外节点有占位低值（低于全部采样值），等值线沿走廊边界收口
    grid = res["grid"]["delta"]["time"]
    sampled = {(s["j"], s["i"]) for s in res["samples"]}
    outside_vals = [
        v
        for j, row in enumerate(grid)
        for i, v in enumerate(row)
        if (j, i) not in sampled
    ]
    if outside_vals:
        inside_vals = [s["delta_duration_s"] for s in res["samples"]]
        assert max(outside_vals) <= min(inside_vals)


def test_insert_contour_rings_closed():
    """填色用等值线环必须在采样边界处收口闭合。"""
    res = asyncio.run(
        run_insert_contour(
            MockProvider(), None, ORIGIN, DEST, None, None,
            policy="distance", resolution="coarse",
        )
    )
    for metric in ("distance_contours", "time_contours", "cost_contours"):
        for item in res["contours"][metric]:
            assert item["rings"], item
            for ring in item["rings"]:
                assert len(ring) >= 4
                assert ring[0] == ring[-1]


def test_marching_squares_rect_closed_boundary():
    """值沿列递增时，等值线竖穿上下边界，环应沿边界绕行闭合。"""
    values = [[0, 1, 2, 3], [0, 1, 2, 3], [0, 1, 2, 3]]
    positions = [[(i * 1.0, -j * 1.0) for i in range(4)] for j in range(3)]
    rings = marching_squares_rect_closed(values, positions, 1.5)
    assert len(rings) == 1
    ring = rings[0]
    assert ring[0] == ring[-1]
    # 环应覆盖右半边界（值 ≥ 1.5 的区域），而不是用弦切过内部
    assert max(p[0] for p in ring) == 3.0
    assert min(p[1] for p in ring) == -2.0 and max(p[1] for p in ring) == 0.0
    # 全部低于 level：无环
    assert marching_squares_rect_closed([[0] * 4] * 3, positions, 1.5) == []
    # 内部峰：闭合环不触采样边界
    peak = [[max(0.0, 2.5 - abs(i - 1.5) - abs(j - 1.0)) for i in range(5)] for j in range(3)]
    pos2 = [[(i * 1.0, -j * 1.0) for i in range(5)] for j in range(3)]
    inner = marching_squares_rect_closed(peak, pos2, 1.2)
    assert inner and all(r[0] == r[-1] for r in inner)
    for r in inner:
        xs = [p[0] for p in r]
        ys = [p[1] for p in r]
        assert min(xs) > 0 and max(xs) < 4 and min(ys) > -2 and max(ys) < 0


def test_insert_contour_rebuild_with_custom_levels():
    """自定义阈值从已存网格零成本重建等值线。"""
    res = asyncio.run(
        run_insert_contour(
            MockProvider(), None, ORIGIN, DEST, None, None,
            policy="time", resolution="coarse",
        )
    )
    rebuild_contours(res, {"time": [120.0, 300.0, 600.0]})
    assert res["params"]["levels"]["time"] == [120.0, 300.0, 600.0]
    items = res["contours"]["time_contours"]
    assert [it["level"] for it in items] == [120.0, 300.0, 600.0]
    for it in items:
        assert it["rings"]
        for ring in it["rings"]:
            assert len(ring) >= 4
            assert ring[0] == ring[-1]
    # 未指定的指标保持有等值线（自动档或上次阈值）
    assert res["contours"]["distance_contours"]


def test_insert_contour_medium_shape():
    res = asyncio.run(
        run_insert_contour(
            MockProvider(), None, ORIGIN, DEST, None, None,
            policy="cost", resolution="medium",
        )
    )
    target = RESOLUTIONS["medium"]
    assert res["params"]["resolution"] == "medium"
    assert 0.5 * target <= res["params"]["sample_count"] <= 1.6 * target
    assert len(res["samples"]) == res["params"]["sample_count"]
    assert res["params"]["half_w_m"] > 0
    assert res["params"]["route_length_m"] > 0


def test_extract_contour_rings_have_sides():
    """每个等值线环带 side 标注：山丘环内侧为 high，凹陷环内侧为 low。"""
    from app.services.insert_contour import _extract_contours

    n = 12
    positions = [[(116.0 + i * 0.01, 39.0 + j * 0.01) for i in range(n)] for j in range(n)]

    def run(values):
        return _extract_contours(values, positions, [5.0], 1e-6)

    # 中心山丘：全部环为 high
    hill = [[10.0 - 0.6 * (abs(i - 5.5) + abs(j - 5.5)) for i in range(n)] for j in range(n)]
    items = run(hill)
    assert items, "山丘场应提取出等值线"
    assert all(side == "high" for it in items for side in it["sides"])

    # 中心凹陷（四周高、中间低）：会出现 low 环
    dip = [[0.0 + 0.6 * (abs(i - 5.5) + abs(j - 5.5)) for i in range(n)] for j in range(n)]
    items = run(dip)
    assert items, "凹陷场应提取出等值线"
    assert any(side == "low" for it in items for side in it["sides"])


def test_extract_contours_mask_keeps_boundary_values():
    """走廊外 padding 在插值/平滑前应替换成最近走廊内值：
    边界内侧格点不因悬崖平滑被拖到档位以下。"""
    from app.services.insert_contour import _extract_contours

    n = 10
    positions = [[(116.0 + i * 0.01, 39.0 + j * 0.01) for i in range(n)] for j in range(n)]
    inside_mask = [[i <= 4 for i in range(n)] for j in range(n)]
    # 走廊内：cols 0-3 = 10；col 4 = 7（rows 0-2 有个 3 的真实低值凹陷）
    # 走廊外（cols 5-9）= padding −1
    grid = [[-100.0] * n for _ in range(n)]
    for j in range(n):
        for i in range(4):
            grid[j][i] = 10.0
        grid[j][4] = 3.0 if j < 3 else 7.0
    probe = positions[5][4]  # 走廊边界列上的格点（真实值 7 ≥ 5）
    probe_out = [positions[5][4][0] + 0.005, positions[5][4][1]]  # 边界列与 padding 列的中点

    rings_masked = _extract_contours(grid, positions, [5.0], 1e-6, inside_mask)
    assert any(point_in_ring(probe, r) for it in rings_masked for r in it["rings"]), \
        "带 mask 时边界内侧格点（值 7 ≥ 5）应在等值线内"
    assert any(point_in_ring(probe_out, r) for it in rings_masked for r in it["rings"]), \
        "带 mask 时最近值延伸区也在等值线内"

    rings_nomask = _extract_contours(grid, positions, [5.0], 1e-6)
    # 无 mask 时悬崖被平滑抹开，延伸区被 padding 拖到 5 以下
    assert not any(point_in_ring(probe_out, r) for it in rings_nomask for r in it["rings"]), \
        "无 mask 时对照：延伸区格点应被悬崖平滑拖出等值线"
