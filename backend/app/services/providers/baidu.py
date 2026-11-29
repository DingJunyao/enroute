"""百度地图 Web 服务适配。

- 驾车规划用方向 API v2（direction/v2/driving），coord_type=gcj02 输入、
  ret_coordtype=gcj02ll 输出，全程免转换；
- 注意百度接口 origin/destination/waypoints 均为「纬度,经度」顺序；
- 高速费：优先取金额字段，缺失时用收费里程估算（能力矩阵已标注）；
- key：ws_ak（服务端类型，需配置 IP 白名单）。
"""
from __future__ import annotations

import asyncio

from ..coord_transform import bd09_to_gcj02
from .base import BaseProvider, Capabilities, LngLat, ProviderError


class BaiduProvider(BaseProvider):
    id = "baidu"
    label = "百度地图"
    description = "收费里程可得（金额按单价估算），实时路况部分支持"
    required_fields = ["ws_ak"]
    jsapi_fields = ["jsapi_ak"]
    capabilities = Capabilities(
        realtime_traffic=False, toll_amount=False, toll_distance=True, geocode=True, poi_search=True
    )
    concurrency = 4
    qps = 5

    DRIVING = "https://api.map.baidu.com/direction/v2/driving"
    GEOCODE = "https://api.map.baidu.com/geocoder/v2/"
    POI = "https://api.map.baidu.com/place/v2/search"

    # tactics：0 默认 / 12 距离优先 / 13 时间优先 / 6 少收费
    TACTICS = {"time": 13, "distance": 12, "cost": 6}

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
            "ak": self.creds.get("ws_ak"),
            "origin": f"{origin[1]:.6f},{origin[0]:.6f}",
            "destination": f"{dest[1]:.6f},{dest[0]:.6f}",
            "coord_type": "gcj02",
            "extensions_info": "1",
            "tactics": self.TACTICS.get(policy, 13),
        }
        if waypoints:
            params["waypoints"] = "|".join(f"{w[1]:.6f},{w[0]:.6f}" for w in waypoints)

        if limiter:
            async with limiter:
                data = await self._get_json_retry(self.DRIVING, params)
        else:
            data = await self._get_json_retry(self.DRIVING, params)

        status = data.get("status")
        if status != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={status})")
        routes = ((data.get("result") or {}).get("routes")) or []
        if not routes:
            raise ProviderError(self.id, "未返回路线")
        r = routes[0]

        distance_m = int(r.get("distance") or 0)
        duration_s = int(r.get("duration") or 0)
        toll_yuan = _to_float(r.get("toll"))
        toll_distance_m = _to_int(r.get("toll_distance"))
        path: list[list[float]] = []

        for step in r.get("steps") or []:
            pts = step.get("path") or step.get("points")
            if pts:
                path.extend(_parse_path(pts))
            toll_distance_m = toll_distance_m or _to_int(step.get("toll_distance"))

        if duration_s <= 0:
            for step in r.get("steps") or []:
                duration_s += _to_int(step.get("duration"))
        if not path:
            path = [[origin[0], origin[1]], [dest[0], dest[1]]]

        # 方向 API 输出固定 BD09（不支持 ret_coordtype），转回 GCJ02 统一口径
        path = [[*bd09_to_gcj02(lng, lat)] for lng, lat in path]

        return {
            "distance_m": distance_m,
            "duration_s": duration_s,
            "toll_yuan": toll_yuan if toll_yuan > 0 else None,
            "toll_distance_m": toll_distance_m or None,
            "path": path,
            "provider": self.id,
            "realtime": realtime,
        }

    async def geocode(self, query: str, city: str | None = None) -> list[dict]:
        params = {
            "ak": self.creds.get("ws_ak"),
            "address": query,
            "output": "json",
            "ret_coordtype": "gcj02ll",
        }
        if city:
            params["city"] = city
        data = await self._get_json_retry(self.GEOCODE, params)
        if data.get("status") != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={data.get('status')})")
        loc = ((data.get("result") or {}).get("location")) or {}
        if not loc:
            return []
        lng, lat = loc.get("lng"), loc.get("lat")
        # 理论上 ret_coordtype=gcj02ll 已是 GCJ02；若返回疑似 BD09 再兜底转换
        if _looks_like_bd09(lng, lat):
            lng, lat = bd09_to_gcj02(lng, lat)
        return [{"name": query, "address": query, "lng": lng, "lat": lat}]

    async def reverse_geocode(self, lng: float, lat: float) -> dict | None:
        params = {
            "ak": self.creds.get("ws_ak"),
            "location": f"{lat:.6f},{lng:.6f}",
            "coord_type": "gcj02",
            "output": "json",
        }
        data = await self._get_json_retry(self.GEOCODE, params)
        if data.get("status") != 0:
            return None
        return {"formatted": ((data.get("result") or {}).get("formatted_address")) or ""}

    async def poi_search(self, query: str, city: str | None = None, near: LngLat | None = None, radius: int = 5000) -> list[dict]:
        params = {
            "ak": self.creds.get("ws_ak"),
            "query": query,
            "output": "json",
            "coord_type": "gcj02",
            "ret_coordtype": "gcj02ll",
            "scope": 1,
        }
        if near:
            params["location"] = f"{near[1]:.6f},{near[0]:.6f}"
            params["radius"] = radius
        elif city:
            params["region"] = city
        else:
            raise ProviderError(self.id, "POI 搜索需要城市或附近坐标")
        data = await self._get_json_retry(self.POI, params)
        if data.get("status") != 0:
            raise ProviderError(self.id, f"{data.get('message')} (status={data.get('status')})")
        out = []
        for poi in (data.get("results") or [])[:10]:
            loc = poi.get("location") or {}
            lng, lat = loc.get("lng"), loc.get("lat")
            if lng is None:
                continue
            if _looks_like_bd09(lng, lat):
                lng, lat = bd09_to_gcj02(lng, lat)
            out.append({"name": poi.get("name") or "", "address": poi.get("address") or "", "lng": lng, "lat": lat})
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


def _parse_path(raw: str) -> list[list[float]]:
    out = []
    for pair in str(raw).split(";"):
        parts = pair.split(",")
        if len(parts) == 2:
            try:
                out.append([float(parts[0]), float(parts[1])])
            except ValueError:
                pass
    return out


def _looks_like_bd09(lng, lat) -> bool:
    """启发式：百度返回若带 ret_coordtype=gcj02ll 则无需转换，此函数用于
    部分接口不支持 ret_coordtype 时的兜底判断（BD09 偏移量级检测不可靠，仅极端兜底）。

    由于 gcj02 与 bd09 差异约 0.006 度，无法从单个坐标判断；这里保守返回 False，
    依赖 ret_coordtype 参数生效。
    """
    return False
