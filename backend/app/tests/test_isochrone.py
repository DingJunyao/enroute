"""等值线与等时圈测试。"""
import asyncio

from app.services import geo, isochrone
from app.services.contour import marching_squares


def test_sample_points_count():
    pts = isochrone.sample_points((116.4, 39.9), [4, 8, 14])
    assert len(pts) == 16 * 3
    assert pts[0]["bearing"] == 0
    assert pts[-1]["radius_km"] == 14
    # 方向 0（正北）应在起点北侧
    north = pts[0]
    assert north["lat"] > 39.9


def test_interpolate_grid_shape():
    radii = [4.0, 8.0, 14.0]
    matrix = [[float(r) * 1000 for r in radii] for _ in range(16)]  # 各方向相同
    grid = isochrone.interpolate_grid(matrix, radii)
    assert len(grid) == isochrone.GRID_RADII
    assert len(grid[0]) == isochrone.GRID_ANGLES
    assert grid[0][0] == 0.0  # 起点
    # 各方向值一致 → 同一行内所有值相同
    assert all(abs(v - grid[10][0]) < 1e-6 for v in grid[10])
    # 半径维度应单调不减
    col = [grid[j][0] for j in range(len(grid))]
    assert all(col[j + 1] >= col[j] - 1e-6 for j in range(len(col) - 1))


def test_impute_fills_missing():
    radii = [4.0, 8.0, 14.0]
    matrix = [[1000, 2000, 3000] for _ in range(16)]
    matrix[3][1] = None   # 同方向缺失 → 最近有效环按半径比例
    matrix[5][2] = None
    filled = isochrone._impute(matrix, radii)
    assert abs(filled[3][1] - 2000) < 400  # 比例缩放近似
    # [5][2]: 最近有效环 j=1 (2000@8km) 按比例外推 14/8 → 3500
    assert abs(filled[5][2] - 3500) < 1e-6


def test_marching_squares_closed_ring():
    # 合成网格：值 = 到中心逻辑距离，等值线应为闭合环
    rows, cols = 10, 40
    center = (5, 20)
    values = []
    positions = []
    import math

    for j in range(rows):
        vr = []
        pr = []
        for i in range(cols):
            # 值 = 逻辑距离×10；列方向用最近环绕距离
            di = min(abs(i - center[1]), cols - abs(i - center[1]))
            dj = abs(j - center[0])
            vr.append(math.hypot(di, dj) * 10)
            pr.append((116.0 + i * 0.001, 39.0 + j * 0.001))
        values.append(vr)
        positions.append(pr)

    rings = marching_squares(values, positions, 30.0)
    assert rings, "应提取出等值线"
    ring = max(rings, key=len)
    assert ring[0] == ring[-1], "等值线必须闭合"
    # 环长应大于 10 个点
    assert len(ring) >= 10


def test_marching_squares_no_level():
    values = [[0.0] * 8 for _ in range(4)]
    positions = [[(116.0 + i * 0.01, 39.0 + j * 0.01) for i in range(8)] for j in range(4)]
    assert marching_squares(values, positions, 999.0) == []


def test_mock_provider_route():
    from app.services.providers.mock import MockProvider

    p = MockProvider({})
    res = asyncio.run(p.route((116.4, 39.9), (116.55, 39.95)))
    assert res["distance_m"] > geo.haversine_m((116.4, 39.9), (116.55, 39.95))
    assert res["duration_s"] > 0
    assert len(res["path"]) > 5
    # 途经点应比直达更长
    res_wp = asyncio.run(p.route((116.4, 39.9), (116.55, 39.95), waypoints=[(116.3, 40.0)]))
    assert res_wp["distance_m"] > res["distance_m"]


def test_tencent_duration_normalize():
    from app.services.providers.tencent import TencentProvider

    # 20km, 1500 → 13.3 m/s 合理 → 按秒
    assert TencentProvider._normalize_duration(1500, 20000) == 1500
    # 20km, 25 → 若按秒则 800m/s 荒谬；按分钟则 13m/s 合理 → ×60
    assert TencentProvider._normalize_duration(25, 20000) == 1500


def test_query_point_within_range():
    origin = (116.4, 39.9)
    radii = [4.0, 8.0, 14.0]
    pts = isochrone.sample_points(origin, radii)
    samples = [
        {**p, "ok": True,
         "distance_m": p["radius_km"] * 1000 * 1.25,
         "duration_s": p["radius_km"] * 300,
         "cost_yuan": p["radius_km"] * 2.5}
        for p in pts
    ]
    result = {
        "params": {"radii_km": radii},
        "samples": samples,
    }
    q = isochrone.query_point(origin, result, 116.49, 39.9)  # 正东约 8km
    assert 0 < q["duration_s"] < 14 * 300 * 1.2
    assert q["distance_m"] > 4000
    assert "note" in q
