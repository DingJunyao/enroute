"""演示模式 Provider：无任何 key 时用直线估算模拟规划，结果仅用于体验流程。"""
from __future__ import annotations

import math

from .. import cost as cost_svc
from .. import geo, time_model
from .base import BaseProvider, Capabilities, LngLat

BASE_SPEED_KMH = 45.0  # 平峰平均车速假设


class MockProvider(BaseProvider):
    id = "mock"
    label = "演示模式（估算）"
    description = "未配置任何服务商 key 时的估算数据：直线距离×绕行系数，不反映真实路况"
    required_fields = []
    capabilities = Capabilities(toll_amount=True)  # 金额来自本地估算

    async def route(
        self,
        origin: LngLat,
        dest: LngLat,
        *,
        waypoints: list[LngLat] | None = None,
        policy: str = "time",
        realtime: bool = False,
        include_traffic: bool = False,
        avoid_tolls: bool = False,
        avoid_ferry: bool = False,
        avoid_highway: bool = False,
        limiter=None,
    ) -> dict:
        points = [origin] + list(waypoints or []) + [dest]
        straight = sum(geo.haversine_m(points[i], points[i + 1]) for i in range(len(points) - 1))
        # 绕行系数：短途相对更高（路网密度），长途趋近 1.25
        detour = 1.45 if straight < 3000 else (1.30 if straight < 12000 else 1.25)
        if policy == "distance":
            detour = 1.22
        elif policy == "cost":
            # 成本优先：绕开收费路段，路程略长
            detour *= 1.06
        distance_m = straight * detour
        # 静态耗时（不乘时段系数，缩放由路由服务层统一处理）
        duration_s = max(60, round(distance_m / (BASE_SPEED_KMH / 3.6)))
        return {
            "distance_m": int(distance_m),
            "duration_s": duration_s,
            "toll_yuan": 0.0 if policy == "cost" else cost_svc.estimate_toll_yuan(distance_m, None),
            "toll_distance_m": None,
            "path": self._fake_path(points),
            "provider": self.id,
            "realtime": False,
        }

    def _fake_path(self, points: list[LngLat], n: int = 40) -> list[list[float]]:
        """生成带轻微摆动的假路径，仅用于演示显示。"""
        if len(points) < 2:
            return []
        path: list[list[float]] = []
        segments = len(points) - 1
        total = 0.0
        cum = []
        for i in range(segments):
            total += geo.haversine_m(points[i], points[i + 1])
            cum.append(total)
        for k in range(n + 1):
            t = k / n * total
            seg = 0
            while seg < segments - 1 and cum[seg] < t:
                seg += 1
            seg_len = cum[seg] - (cum[seg - 1] if seg > 0 else 0.0)
            frac = (t - (cum[seg - 1] if seg > 0 else 0.0)) / seg_len if seg_len > 0 else 0.0
            a, b = points[seg], points[seg + 1]
            lng = a[0] + (b[0] - a[0]) * frac
            lat = a[1] + (b[1] - a[1]) * frac
            # 垂直方向正弦摆动（确定性，无随机）
            offset = math.sin(k / n * math.pi * 6) * 0.0018
            dx = b[1] - a[1]
            dy = b[0] - a[0]
            norm = math.hypot(dx, dy) or 1.0
            path.append([lng + dx / norm * offset, lat - dy / norm * offset])
        return path
