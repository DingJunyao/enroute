"""可达性（等时圈/等距圈/等成本圈）分析。

流程：极坐标采样（16 方向 × N 半径圈）→ 并发路径规划 → 缺损修补 →
极坐标网格插值（角度 72 档 × 半径 28 档）→ marching squares 生成三组等值线。
"""
from __future__ import annotations

import asyncio
import math
from datetime import datetime

from . import cost as cost_svc
from . import geo, time_model
from .contour import marching_squares

N_DIRECTIONS = 16
GRID_ANGLES = 144
GRID_RADII = 40
# 重点地点局部校正半径：把该点实测值与插值值的偏差按距离线性衰减抹平
FOCUS_RADIUS_KM = 5.0

DEFAULT_RADII_KM = [4.0, 8.0, 14.0]
DEFAULT_TIME_LEVELS_S = [900, 1800, 2700, 3600]
DEFAULT_DISTANCE_LEVELS_M = [5000, 10000, 20000, 50000]
DEFAULT_COST_LEVELS_YUAN = [5, 10, 20, 50]


def sample_points(origin: tuple[float, float], radii_km: list[float]) -> list[dict]:
    """生成采样点：每个方向 × 每个半径。"""
    pts: list[dict] = []
    for d in range(N_DIRECTIONS):
        bearing = d * 360.0 / N_DIRECTIONS
        for r_km in radii_km:
            lng, lat = geo.destination_point(origin, bearing, r_km * 1000)
            pts.append({"direction": d, "bearing": bearing, "radius_km": r_km, "lng": lng, "lat": lat})
    return pts


def _impute(matrix: list[list[float | None]], radii_km: list[float]) -> list[list[float]]:
    """修补失败采样：先同方向最近有效环按半径比例缩放，再取相邻方向平均。"""
    n_dir = len(matrix)
    n_ring = len(matrix[0]) if n_dir else 0
    out: list[list[float]] = [[0.0] * n_ring for _ in range(n_dir)]

    for d in range(n_dir):
        row = matrix[d]
        valid = [(j, float(v)) for j, v in enumerate(row) if v is not None]
        for j in range(n_ring):
            if row[j] is not None:
                out[d][j] = float(row[j])
                continue
            if not valid:
                out[d][j] = -1.0  # 标记，待相邻方向填充
                continue
            j_near, v_near = min(valid, key=lambda t: abs(t[0] - j))
            # 按半径比例缩放（距离严格线性，时间/成本近似）
            scale = radii_km[j] / radii_km[j_near] if radii_km[j_near] > 0 else 1.0
            out[d][j] = v_near * scale

    for d in range(n_dir):
        for j in range(n_ring):
            if out[d][j] < 0:
                neighbors = [out[(d + dd) % n_dir][j] for dd in (-1, 1) if out[(d + dd) % n_dir][j] >= 0]
                out[d][j] = sum(neighbors) / len(neighbors) if neighbors else 0.0
    return out


def interpolate_grid(matrix: list[list[float]], radii_km: list[float]) -> list[list[float]]:
    """极坐标插值 → 均匀网格值。

    返回 rows=GRID_RADII（半径从 0 到最外圈），cols=GRID_ANGLES（5° 一档）。
    """
    n_dir = len(matrix)
    r_max = radii_km[-1]
    grid: list[list[float]] = []

    for j in range(GRID_RADII):
        r = r_max * j / (GRID_RADII - 1)
        row: list[float] = []
        for i in range(GRID_ANGLES):
            ang = i * 360.0 / GRID_ANGLES
            if r <= 1e-6:
                row.append(0.0)
                continue
            # 相邻方向（周期环绕）
            pos_in_dir = ang / (360.0 / n_dir)
            d0 = int(math.floor(pos_in_dir)) % n_dir
            d1 = (d0 + 1) % n_dir
            w_dir = pos_in_dir - math.floor(pos_in_dir)

            # 相邻半径环
            if r <= radii_km[0]:
                # 首圈以内：没有采样，按「中心 0 → 首圈」线性过渡，
                # 不能向首圈外反向外推（那会把跨江/跨河的首圈值放大到近处）
                v0 = matrix[d0][0] * (1 - w_dir) + matrix[d1][0] * w_dir
                row.append(v0 * (r / radii_km[0]))
                continue
            ring_pos = next((jj for jj in range(1, len(radii_km)) if r <= radii_km[jj]), None)
            if ring_pos is None:
                j0 = j1 = len(radii_km) - 1
                w_r = 0.0
            else:
                j1 = ring_pos
                j0 = j1 - 1
                rr0, rr1 = radii_km[j0], radii_km[j1]
                w_r = 0.0 if rr1 <= rr0 else (r - rr0) / (rr1 - rr0)

            v0 = matrix[d0][j0] * (1 - w_dir) + matrix[d1][j0] * w_dir
            v1 = matrix[d0][j1] * (1 - w_dir) + matrix[d1][j1] * w_dir
            row.append(v0 * (1 - w_r) + v1 * w_r)
        grid.append(row)
    return grid


def build_positions(origin: tuple[float, float], radii_grid_km: list[float]) -> list[list[tuple[float, float]]]:
    """网格节点真实经纬度（半径 0 行即起点）。角度列与 interpolate_grid 一致。"""
    pos: list[list[tuple[float, float]]] = []
    for r in radii_grid_km:
        row: list[tuple[float, float]] = []
        for i in range(GRID_ANGLES):
            if r <= 1e-6:
                row.append((origin[0], origin[1]))
            else:
                ang = i * 360.0 / GRID_ANGLES
                row.append(geo.destination_point(origin, ang, r * 1000))
        pos.append(row)
    return pos


def metrics_levels(params: dict, metric: str) -> list[float]:
    key_map = {
        "time": ("time_levels", DEFAULT_TIME_LEVELS_S),
        "distance": ("distance_levels", DEFAULT_DISTANCE_LEVELS_M),
        "cost": ("cost_levels", DEFAULT_COST_LEVELS_YUAN),
    }
    k, default = key_map[metric]
    # 兼容两种存放：请求参数用 time_levels，持久化结果用 levels.{metric}
    levels = params.get(k)
    if levels is None:
        levels = (params.get("levels") or {}).get(metric)
    return [float(x) for x in (levels or default)]


def make_contours(grids: dict, positions: list[list[tuple[float, float]]], params: dict) -> dict:
    out = {}
    for metric, key in (
        ("time", "time_contours"),
        ("distance", "distance_contours"),
        ("cost", "cost_contours"),
    ):
        levels = metrics_levels(params, metric)
        grid = grids[f"{metric}_grid"]
        items = []
        for lv in sorted(levels):
            rings = marching_squares(grid, positions, lv)
            if not rings:
                continue
            items.append({"level": lv, "rings": rings})
        out[key] = items
    return out


def _grid_matrices(samples: list[dict], radii_km: list[float]) -> dict[str, list[list[float | None]]]:
    """把采样结果整理成 方向 × 半径 矩阵（失败点为 None，交给 _impute 修补）。"""
    n_ring = len(radii_km)
    matrices: dict[str, list[list[float | None]]] = {
        "time_grid": [[None] * n_ring for _ in range(N_DIRECTIONS)],
        "distance_grid": [[None] * n_ring for _ in range(N_DIRECTIONS)],
        "cost_grid": [[None] * n_ring for _ in range(N_DIRECTIONS)],
    }
    key_map = {"time_grid": "duration_s", "distance_grid": "distance_m", "cost_grid": "cost_yuan"}
    for s in samples:
        if not s.get("ok"):
            continue
        d = s["direction"]
        ring = radii_km.index(s["radius_km"])
        for grid_key, sample_key in key_map.items():
            matrices[grid_key][d][ring] = s.get(sample_key)
    return matrices


def _grid_value_at(grid: list[list[float]], positions: list[list[tuple[float, float]]], lng: float, lat: float) -> float | None:
    """按极坐标双线性插值读取网格任意点的值（与前端悬停一致）。"""
    rows = len(positions)
    cols = len(positions[0]) if rows else 0
    if rows < 2 or cols < 3:
        return None
    origin = positions[0][0]
    r_max = geo.haversine_m(origin, positions[-1][0])
    if r_max <= 0:
        return None
    d = geo.haversine_m(origin, (lng, lat))
    if d > r_max:
        return None
    bearing = geo.bearing_deg(origin, (lng, lat))
    fr = (d / r_max) * (rows - 1)
    j0 = int(fr)
    j1 = min(rows - 1, j0 + 1)
    wr = fr - j0
    fc = (bearing / 360.0) * cols
    i0 = int(fc) % cols
    i1 = (i0 + 1) % cols
    wa = fc - math.floor(fc)
    return (
        grid[j0][i0] * (1 - wa) * (1 - wr)
        + grid[j0][i1] * wa * (1 - wr)
        + grid[j1][i0] * (1 - wa) * wr
        + grid[j1][i1] * wa * wr
    )


def _apply_focus_correction(
    grids: dict[str, list[list[float]]],
    positions: list[list[tuple[float, float]]],
    focus_results: list[dict] | None,
    radius_km: float = FOCUS_RADIUS_KM,
) -> None:
    """重点地点实测值 → 局部校正：以插值误差为修正量，按距离线性衰减。

    只改动该点周边 radius_km 内的网格节点，远离重点地点的等值线不受影响。
    """
    if not focus_results:
        return
    rows = len(positions)
    cols = len(positions[0]) if rows else 0
    key_map = (("time_grid", "duration_s"), ("distance_grid", "distance_m"), ("cost_grid", "cost_yuan"))
    radius_m = radius_km * 1000.0
    for fr in focus_results:
        if not fr.get("ok"):
            continue
        for grid_key, sample_key in key_map:
            grid = grids[grid_key]
            base = _grid_value_at(grid, positions, fr["lng"], fr["lat"])
            actual = fr.get(sample_key)
            if base is None or actual is None:
                continue
            delta = float(actual) - base
            if abs(delta) < 1e-9:
                continue
            for j in range(rows):
                for i in range(cols):
                    d = geo.haversine_m(positions[j][i], (fr["lng"], fr["lat"]))
                    if d <= radius_m:
                        grid[j][i] = max(0.0, grid[j][i] + delta * (1 - d / radius_m))


def build_grids_and_contours(
    samples: list[dict],
    origin: tuple[float, float],
    radii_km: list[float],
    params: dict,
    focus_results: list[dict] | None = None,
) -> dict:
    """由采样点生成插值网格与等值线（分辨率取当前 GRID_* 常量）。"""
    filled = {k: _impute(v, radii_km) for k, v in _grid_matrices(samples, radii_km).items()}
    grids = {k: interpolate_grid(v, radii_km) for k, v in filled.items()}
    radii_grid = [radii_km[-1] * j / (GRID_RADII - 1) for j in range(GRID_RADII)]
    positions = build_positions(origin, radii_grid)
    _apply_focus_correction(grids, positions, focus_results)
    return {
        "grids": grids,
        "grid_meta": {
            "angles_deg": [i * 360.0 / GRID_ANGLES for i in range(GRID_ANGLES)],
            "radii_km": radii_grid,
        },
        "contours": make_contours(grids, positions, params),
    }


def rebuild_from_samples(result: dict) -> dict:
    """用已存采样点重建网格与等值线（可提升分辨率，零 API 成本）。"""
    origin = (result["origin"]["lng"], result["origin"]["lat"])
    rebuilt = build_grids_and_contours(
        result.get("samples", []),
        origin,
        [float(x) for x in result["params"]["radii_km"]],
        result["params"],
        result.get("focus_results"),
    )
    result.update(rebuilt)
    return result


def _parse_depart(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


async def run_isochrone(
    provider,
    origin: tuple[float, float],
    params: dict,
    settings: dict | None,
    route_fn,
    progress_cb=None,
) -> dict:
    """执行可达性分析。

    route_fn(origin, dest, *, policy, realtime, limiter) -> RouteResult dict（duration 已按时段缩放）
    """
    radii_km = [float(x) for x in (params.get("radii_km") or DEFAULT_RADII_KM)]
    policy = params.get("policy") or "time"
    depart_at = _parse_depart(params.get("depart_at"))
    realtime = depart_at is None and provider.capabilities.realtime_traffic

    samples_cfg = sample_points(origin, radii_km)
    total = len(samples_cfg)
    limiter = asyncio.Semaphore(getattr(provider, "concurrency", 4))
    done_count = 0

    async def _one(s: dict) -> dict:
        nonlocal done_count
        base = {k: s[k] for k in ("direction", "bearing", "radius_km", "lng", "lat")}
        try:
            res = await route_fn(
                origin,
                (s["lng"], s["lat"]),
                policy=policy,
                realtime=realtime,
                limiter=limiter,
            )
            item = {
                **base,
                "ok": True,
                "distance_m": res["distance_m"],
                "duration_s": res["duration_s"],
                "cost_yuan": round(cost_svc.route_cost_yuan(res, settings), 2),
                "toll_yuan": res.get("toll_yuan"),
            }
        except Exception as exc:  # 单点失败不中断整体
            item = {
                **base,
                "ok": False,
                "error": str(exc)[:200],
                "distance_m": None,
                "duration_s": None,
                "cost_yuan": None,
                "toll_yuan": None,
            }
        done_count += 1
        if progress_cb:
            progress_cb(done_count / total)
        return item

    results = await asyncio.gather(*[_one(s) for s in samples_cfg])

    ok_rate = sum(1 for r in results if r["ok"]) / total if total else 0.0
    if ok_rate < 0.5:
        raise RuntimeError(f"采样失败率过高（{1 - ok_rate:.0%} 失败），请检查服务商配置或稍后重试")

    # 重点地点：逐点单独求值（每点 1 次请求），并对周边网格做局部校正
    focus_points = params.get("focus_points") or []
    focus_results: list[dict] = []
    if focus_points:

        async def _focus(fp: dict) -> dict:
            base = {"name": fp.get("name") or "重点地点", "lng": float(fp["lng"]), "lat": float(fp["lat"])}
            try:
                res = await route_fn(origin, (base["lng"], base["lat"]), policy=policy, realtime=realtime, limiter=limiter)
                return {
                    **base,
                    "ok": True,
                    "distance_m": res["distance_m"],
                    "duration_s": res["duration_s"],
                    "cost_yuan": round(cost_svc.route_cost_yuan(res, settings), 2),
                    "toll_yuan": res.get("toll_yuan"),
                }
            except Exception as exc:
                return {**base, "ok": False, "error": str(exc)[:200], "distance_m": None, "duration_s": None, "cost_yuan": None, "toll_yuan": None}

        focus_results = list(await asyncio.gather(*[_focus(fp) for fp in focus_points]))
        if progress_cb:
            progress_cb(1.0)

    built = build_grids_and_contours(results, origin, radii_km, params, focus_results)
    grids, contours = built["grids"], built["contours"]

    return {
        "origin": {"lng": origin[0], "lat": origin[1]},
        "params": {
            "policy": policy,
            "radii_km": radii_km,
            "realtime": realtime,
            "depart_at": params.get("depart_at"),
            "levels": {
                "time": metrics_levels(params, "time"),
                "distance": metrics_levels(params, "distance"),
                "cost": metrics_levels(params, "cost"),
            },
        },
        "samples": results,
        "focus_results": focus_results,
        "focus_radius_km": FOCUS_RADIUS_KM,
        "grid_meta": built["grid_meta"],
        "grids": grids,
        "contours": contours,
        "ok_rate": round(ok_rate, 3),
        "provider": provider.id,
        "realtime": realtime,
    }


def _interp_sample_values(
    origin: tuple[float, float],
    samples: list[dict],
    radii_km: list[float],
    lng: float,
    lat: float,
) -> tuple[dict[str, float], float, float]:
    """按极坐标（方向 × 半径）插值出任意点的三项指标。"""
    distance_to = geo.haversine_m(origin, (lng, lat))
    bearing = geo.bearing_deg(origin, (lng, lat))
    n_dir = N_DIRECTIONS

    pos_in_dir = bearing / (360.0 / n_dir)
    d0 = int(math.floor(pos_in_dir)) % n_dir
    d1 = (d0 + 1) % n_dir
    w_dir = pos_in_dir - math.floor(pos_in_dir)

    r_km = distance_to / 1000.0
    vals: dict[str, float] = {}
    for key in ("duration_s", "distance_m", "cost_yuan"):
        matrix = [[None] * len(radii_km) for _ in range(n_dir)]
        for s in samples:
            if not s.get("ok"):
                continue
            ring = radii_km.index(s["radius_km"])
            matrix[s["direction"]][ring] = s.get(key) or 0.0
        filled = _impute(matrix, radii_km)

        ring_pos = next((jj for jj in range(1, len(radii_km)) if r_km <= radii_km[jj]), None)
        if ring_pos is None:
            j0 = j1 = len(radii_km) - 1
            w_r = 0.0
        else:
            j1 = ring_pos
            j0 = max(0, j1 - 1)
            rr0, rr1 = radii_km[j0], radii_km[j1]
            w_r = 0.0 if rr1 <= rr0 else min(1.0, (r_km - rr0) / (rr1 - rr0))

        def ring_val(j: int) -> float:
            return filled[d0][j] * (1 - w_dir) + filled[d1][j] * w_dir

        if r_km <= radii_km[0]:
            v = ring_val(0) * (r_km / radii_km[0] if radii_km[0] > 0 else 0.0)
        else:
            v = ring_val(j0) * (1 - w_r) + ring_val(j1) * w_r
        vals[key] = v

    return vals, distance_to, bearing


def query_point(origin: tuple[float, float], result: dict, lng: float, lat: float) -> dict:
    """从已存分析结果的采样点插值查询任意点的 时间/距离/成本。"""
    radii_km = result["params"]["radii_km"]
    samples = result.get("samples", [])
    vals, distance_to, bearing = _interp_sample_values(origin, samples, radii_km, lng, lat)

    # 重点地点附近的查询结果同样按实测值局部校正，保持与地图一致
    radius_m = float(result.get("focus_radius_km") or FOCUS_RADIUS_KM) * 1000.0
    for fr in result.get("focus_results") or []:
        if not fr.get("ok"):
            continue
        d = geo.haversine_m((fr["lng"], fr["lat"]), (lng, lat))
        if d > radius_m:
            continue
        base, _, _ = _interp_sample_values(origin, samples, radii_km, fr["lng"], fr["lat"])
        w = 1 - d / radius_m
        for key in ("duration_s", "distance_m", "cost_yuan"):
            actual = fr.get(key)
            if actual is not None:
                vals[key] = max(0.0, vals[key] + (float(actual) - base[key]) * w)

    return {
        "lng": lng,
        "lat": lat,
        "bearing_deg": round(bearing, 1),
        "distance_to_origin_m": round(distance_to),
        "duration_s": int(vals["duration_s"]),
        "distance_m": int(vals["distance_m"]),
        "cost_yuan": round(vals["cost_yuan"], 2),
        "note": "按采样插值估算",
    }
