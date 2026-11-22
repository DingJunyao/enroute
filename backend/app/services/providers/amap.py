"""高德 Web 服务适配。

- 驾车规划用 v5（direction/driving），strategy：32 高德推荐 / 33 躲避拥堵(实时) / 2 距离优先 / 36 少收费；
  show_fields=cost 返回 duration/tolls/toll_distance。
- 高德坐标原生 GCJ02，无转换。
- key：ws_key（Web服务类型）；jsapi_key + jsapi_security 仅前端显示引擎使用。
"""
from __future__ import annotations

import asyncio

from .base import BaseProvider, Capabilities, LngLat, ProviderError


def _fmt(p: LngLat) -> str:
    return f"{p[0]:.6f},{p[1]:.6f}"


class AmapProvider(BaseProvider):
    id = "amap"
    label = "高德"
    description = "实时路况、高速费金额齐全，推荐"
    required_fields = ["ws_key"]
    jsapi_fields = ["jsapi_key", "jsapi_security"]
    capabilities = Capabilities(
        realtime_traffic=True, toll_amount=True, toll_distance=True, geocode=True, poi_search=True
    )
    concurrency = 4
    qps = 3  # 个人 key 限流档（CUQPS_HAS_EXCEEDED_THE_LIMIT 实测）

    DRIVING = "https://restapi.amap.com/v5/direction/driving"
    GEOCODE = "https://restapi.amap.com/v5/geocode/geo"
    REGEO = "https://restapi.amap.com/v3/geocode/regeo"
    POI = "https://restapi.amap.com/v3/place/text"

    STRATEGY = {"time": 32, "distance": 2, "cost": 36, "realtime": 33}

    async def _get_json_retry(self, url: str, params: dict) -> dict:
        """限流（10021）时退避重试一次。"""
        try:
            return await self._get_json(url, params)
        except ProviderError as exc:
            if "10021" not in str(exc):
                raise
        await asyncio.sleep(0.8)
        return await self._get_json(url, params)

    async def route(
        self,
        origin: LngLat,
        dest: LngLat,
        *,
        waypoints: list[LngLat] | None = None,
        policy: str = "time",
        realtime: bool = False,
        limiter: asyncio.Semaphore | None = None,
    ) -> dict:
        params = {
            "key": self.creds.get("ws_key"),
            "origin": _fmt(origin),
            "destination": _fmt(dest),
            "strategy": self.STRATEGY["realtime"] if realtime else self.STRATEGY.get(policy, 32),
            "show_fields": "cost,polyline",
        }
        if waypoints:
            params["waypoints"] = ";".join(_fmt(w) for w in waypoints)

        if limiter:
            async with limiter:
                data = await self._get_json_retry(self.DRIVING, params)
        else:
            data = await self._get_json_retry(self.DRIVING, params)

        if str(data.get("status")) != "1":
            raise ProviderError(self.id, f"{data.get('info')} (infocode={data.get('infocode')})")
        # v5 与 v3 结构均为 route.paths[]（v5 无 routes 字段）
        paths = (data.get("route") or {}).get("paths") or []
        if not paths:
            raise ProviderError(self.id, "未返回路线")
        r = paths[0]

        distance_m = _to_int(r.get("distance"))
        duration_s = 0
        toll_yuan: float | None = None
        toll_distance_m = 0
        path: list[list[float]] = []

        route_cost = r.get("cost") or {}
        if route_cost.get("duration") is not None:
            duration_s = _to_int(route_cost.get("duration"))
        if route_cost.get("tolls") is not None:
            toll_yuan = _to_float(route_cost.get("tolls"))
        if route_cost.get("toll_distance") is not None:
            toll_distance_m = _to_int(route_cost.get("toll_distance"))

        for step in r.get("steps") or []:
            pl = step.get("polyline")
            if pl:
                for pair in pl.split(";"):
                    parts = pair.split(",")
                    if len(parts) == 2:
                        try:
                            path.append([float(parts[0]), float(parts[1])])
                        except ValueError:
                            pass
            if duration_s == 0:
                duration_s += _to_int((step.get("cost") or {}).get("duration"))
            if route_cost.get("tolls") is None:
                toll_yuan = (toll_yuan or 0.0) + _to_float((step.get("cost") or {}).get("tolls"))
                toll_distance_m += _to_int((step.get("cost") or {}).get("toll_distance"))

        if distance_m <= 0 and path:
            distance_m = int(sum(_dist(path[i], path[i + 1]) for i in range(len(path) - 1)))
        if not path:
            path = [[origin[0], origin[1]], [dest[0], dest[1]]]

        return {
            "distance_m": distance_m,
            "duration_s": duration_s,
            "toll_yuan": toll_yuan,
            "toll_distance_m": toll_distance_m or None,
            "path": path,
            "provider": self.id,
            "realtime": realtime,
        }

    async def geocode(self, query: str, city: str | None = None) -> list[dict]:
        data = await self._get_json(self.GEOCODE, {"key": self.creds.get("ws_key"), "address": query, "city": city})
        if str(data.get("status")) != "1":
            raise ProviderError(self.id, f"{data.get('info')} (infocode={data.get('infocode')})")
        out = []
        for g in data.get("geocodes") or []:
            loc = _parse_loc(g.get("location"))
            if not loc:
                continue
            out.append({"name": g.get("formatted_address") or query, "address": g.get("formatted_address") or "", "lng": loc[0], "lat": loc[1]})
        return out

    async def reverse_geocode(self, lng: float, lat: float) -> dict | None:
        data = await self._get_json(self.REGEO, {"key": self.creds.get("ws_key"), "location": f"{lng:.6f},{lat:.6f}"})
        if str(data.get("status")) != "1":
            return None
        regeo = (data.get("regeocodes") or [{}])[0]
        return {"formatted": regeo.get("formatted_address") or ""}

    async def poi_search(self, query: str, city: str | None = None, near: LngLat | None = None, radius: int = 5000) -> list[dict]:
        params = {"key": self.creds.get("ws_key"), "keywords": query, "offset": 10, "page": 1}
        if city:
            params["city"] = city
        if near:
            params["location"] = _fmt(near)
        data = await self._get_json_retry(self.POI, params)
        if str(data.get("status")) != "1":
            raise ProviderError(self.id, f"{data.get('info')} (infocode={data.get('infocode')})")
        out = []
        for poi in data.get("pois") or []:
            loc = _parse_loc(poi.get("location"))
            if not loc:
                continue
            out.append({"name": poi.get("name") or "", "address": poi.get("address") or "", "lng": loc[0], "lat": loc[1]})
        return out


def _to_int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _to_float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _parse_loc(loc) -> tuple[float, float] | None:
    if not loc or "," not in str(loc):
        return None
    try:
        lng, lat = str(loc).split(",")
        return float(lng), float(lat)
    except ValueError:
        return None


def _dist(a: list[float], b: list[float]) -> float:
    import math

    return math.hypot(a[0] - b[0], a[1] - b[1]) * 111000
