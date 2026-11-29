"""腾讯位置服务 Web 服务适配。

- 驾车规划用 direction/v1/driving，坐标原生 GCJ02；
- 注意腾讯接口 from/to/waypoints 均为「纬度,经度」顺序，polyline 是
  [lat,lng,lat,lng...] 扁平数组；duration 单位存在秒/分钟口径疑问，
  这里用「解算出的车速是否合理」做口径判定（拿到真实 key 后建议核对一次）；
- 无高速费/实时路况字段，能力矩阵标注，由时段系数与估算补齐；
- key：ws_key（WebService 类型）。
"""
from __future__ import annotations

import asyncio

from .base import BaseProvider, Capabilities, LngLat, ProviderError


class TencentProvider(BaseProvider):
    id = "tencent"
    label = "腾讯地图"
    description = "无高速费/实时路况字段，耗时用时段系数补齐"
    required_fields = ["ws_key"]
    jsapi_fields = ["jsapi_key"]
    capabilities = Capabilities(geocode=True, poi_search=True)
    concurrency = 4
    qps = 4

    DRIVING = "https://apis.map.qq.com/ws/direction/v1/driving/"
    GEOCODE = "https://apis.map.qq.com/ws/geocoder/v1/"
    POI = "https://apis.map.qq.com/ws/place/v1/search"

    # policy 为策略 + 偏好的组合：LEAST_TIME 默认实时最快，SHORT_DISTANCE 距离最短，
    # LEAST_FEE 是偏好参数，需与 LEAST_TIME 组合使用。
    POLICY = {"time": "LEAST_TIME", "distance": "SHORT_DISTANCE", "cost": "LEAST_TIME,LEAST_FEE"}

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
        limiter: asyncio.Semaphore | None = None,
    ) -> dict:
        params = {
            "key": self.creds.get("ws_key"),
            "from": f"{origin[1]:.6f},{origin[0]:.6f}",
            "to": f"{dest[1]:.6f},{dest[0]:.6f}",
            "policy": self.POLICY.get(policy, "LEAST_TIME"),
        }
        if waypoints:
            params["waypoints"] = ";".join(f"{w[1]:.6f},{w[0]:.6f}" for w in waypoints)

        if limiter:
            async with limiter:
                data = await self._get_json_retry(self.DRIVING, params)
        else:
            data = await self._get_json_retry(self.DRIVING, params)

        if data.get("status") != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={data.get('status')})")
        routes = ((data.get("result") or {}).get("routes")) or []
        if not routes:
            raise ProviderError(self.id, "未返回路线")
        r = routes[0]

        distance_m = _to_float(r.get("distance"))
        # 部分版本 distance 单位为 km，做一次量级兜底
        if 0 < distance_m < 400 and _to_float(r.get("polyline")):
            pass
        if distance_m > 0 and distance_m < 300:  # <300 视作 km 口径
            distance_m *= 1000

        raw_duration = _to_float(r.get("duration"))
        duration_s = self._normalize_duration(raw_duration, distance_m)

        flat = r.get("polyline") or []
        path: list[list[float]] = []
        if isinstance(flat, list) and len(flat) >= 4:
            for i in range(0, len(flat) - 1, 2):
                path.append([float(flat[i + 1]), float(flat[i])])  # lat,lng → lng,lat
        if not path:
            path = [[origin[0], origin[1]], [dest[0], dest[1]]]

        return {
            "distance_m": int(distance_m),
            "duration_s": int(duration_s),
            "toll_yuan": None,
            "toll_distance_m": None,
            "path": path,
            "provider": self.id,
            "realtime": False,
        }

    @staticmethod
    def _normalize_duration(raw: float, distance_m: float) -> float:
        """腾讯 duration 口径防御：用解算车速判断是秒还是分钟。"""
        if raw <= 0:
            return 0
        speed_as_seconds = distance_m / raw  # m/s
        if 1.5 <= speed_as_seconds <= 60:  # 5.4~216 km/h，秒口径合理
            return raw
        speed_as_minutes = distance_m / (raw * 60)
        if 1.5 <= speed_as_minutes <= 60:
            return raw * 60
        return raw  # 无法判断时按秒处理

    async def geocode(self, query: str, city: str | None = None) -> list[dict]:
        params = {"key": self.creds.get("ws_key"), "address": query}
        if city:
            params["region"] = city
        data = await self._get_json_retry(self.GEOCODE, params)
        if data.get("status") != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={data.get('status')})")
        loc = ((data.get("result") or {}).get("location")) or {}
        if not loc:
            return []
        return [{"name": query, "address": query, "lng": loc.get("lng"), "lat": loc.get("lat")}]

    async def reverse_geocode(self, lng: float, lat: float) -> dict | None:
        data = await self._get_json_retry(
            self.GEOCODE,
            {"key": self.creds.get("ws_key"), "location": f"{lat:.6f},{lng:.6f}", "get_poi": 0},
        )
        if data.get("status") != 0:
            return None
        result = data.get("result") or {}
        return {"formatted": result.get("address") or ((result.get("formatted_addresses") or {}).get("recommend")) or ""}

    async def poi_search(self, query: str, city: str | None = None, near: LngLat | None = None, radius: int = 5000) -> list[dict]:
        params = {"key": self.creds.get("ws_key"), "keyword": query, "page_size": 10, "page_index": 1}
        if near:
            params["boundary"] = f"nearby({near[1]:.6f},{near[0]:.6f},{radius},1)"
        else:
            params["boundary"] = f"region({city or '北京'},0)"
        data = await self._get_json_retry(self.POI, params)
        if data.get("status") != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={data.get('status')})")
        out = []
        for poi in (data.get("data") or [])[:10]:
            loc = poi.get("location") or {}
            if loc.get("lng") is None:
                continue
            out.append({"name": poi.get("title") or "", "address": poi.get("address") or "", "lng": loc["lng"], "lat": loc["lat"]})
        return out


def _to_float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
