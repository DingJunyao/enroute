"""高德 Web 服务适配。

- 驾车规划用 v5（direction/driving），strategy：32 高德推荐 / 33 躲避拥堵(实时) / 2 距离优先 / 1 费用优先（成本优先）；
  show_fields=cost,polyline[,tmcs] 返回 duration/tolls/toll_distance，当前出发时附带 TMC 路况。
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
    concurrency = 3  # 个人 key 并发上限也是 3（10020 并发超限实测）
    qps = 3  # 个人 key QPS 限流档（10021 CUQPS_HAS_EXCEEDED_THE_LIMIT 实测）

    DRIVING = "https://restapi.amap.com/v5/direction/driving"
    GEOCODE = "https://restapi.amap.com/v5/geocode/geo"
    REGEO = "https://restapi.amap.com/v3/geocode/regeo"
    POI = "https://restapi.amap.com/v3/place/text"

    # 成本优先用 strategy=1「费用优先（不走收费路段的最快路线）」。
    # 36「少收费」仍可能选收费轮渡；1 会优先给出低收费/免收费路线。
    # 1 实测仍可能带小额收费（绕城/隧道段），由 _cost_free_alternative 兜底换 35。
    STRATEGY = {"time": 32, "distance": 2, "cost": 1, "realtime": 33}
    STRATEGY_LABELS = {
        1: "费用优先",
        2: "距离优先",
        32: "推荐",
        33: "实时躲避拥堵",
        35: "不走高速",
        36: "少收费",
    }
    supports_avoid = True
    # 实时路况等级：show_fields=tmcs 时按 TMC 返回
    TMC_LEVELS = {"畅通": "smooth", "缓行": "slow", "拥堵": "congested", "严重拥堵": "severe"}

    # 限流重试用基类实现：CUQPS_HAS_EXCEEDED_THE_LIMIT 同时覆盖
    # 10021（QPS 超限）与 10020（并发超限），仅匹配 10021 会漏掉后者。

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
        primary_strategy = self.STRATEGY["realtime"] if realtime else self.STRATEGY.get(policy, 32)
        want_traffic = realtime or include_traffic
        primary = await self._request_driving(
            origin, dest, waypoints, primary_strategy, want_traffic, realtime, limiter
        )
        requested = {"tolls": bool(avoid_tolls), "ferry": bool(avoid_ferry), "highway": bool(avoid_highway)}

        if not any(requested.values()):
            if policy == "cost" and primary.get("has_toll"):
                free = await self._cost_free_alternative(
                    origin, dest, waypoints, primary, want_traffic, realtime, limiter
                )
                if free is not None:
                    # 替换过程记入 avoid 元数据：selected=35 免费、primary=原费用优先，
                    # 前端「避让」面板能看到替代方案与代价
                    req_eff = {"tolls": True, "ferry": False, "highway": False}
                    candidates = []
                    for r in (primary, free):
                        item = self._route_summary(r)
                        item["satisfied"] = self._satisfaction(r, req_eff)
                        candidates.append(item)
                    free["avoid"] = self._avoid_meta(req_eff, free, primary, candidates)
                    free["avoided_ferry"] = False
                    return free
            primary["avoid"] = self._avoid_meta(requested, primary, primary, [self._route_summary(primary)])
            primary["avoided_ferry"] = False
            return primary

        def all_satisfied(route: dict) -> bool:
            sat = self._satisfaction(route, requested)
            return all(sat[key] for key, enabled in requested.items() if enabled)

        def summary(route: dict) -> dict:
            item = self._route_summary(route)
            item["satisfied"] = self._satisfaction(route, requested)
            return item

        candidates = [summary(primary)]
        if all_satisfied(primary):
            primary["avoid"] = self._avoid_meta(requested, primary, primary, candidates)
            primary["avoided_ferry"] = False
            return primary

        alt_strategies: list[int] = []
        if avoid_highway:
            alt_strategies.append(35)
        if avoid_tolls:
            alt_strategies.extend([1, 35])
        if avoid_ferry:
            alt_strategies.extend([32, 2, 1, 35])
        ordered: list[int] = []
        for alt_strategy in alt_strategies:
            if alt_strategy != primary_strategy and alt_strategy not in ordered:
                ordered.append(alt_strategy)
        ordered = ordered[:2]  # 控制额外的服务商调用（主方案之外最多再试 2 个）

        selected: dict | None = None
        for alt_strategy in ordered:
            alt = await self._request_driving(
                origin, dest, waypoints, alt_strategy, want_traffic, False, limiter
            )
            candidates.append(summary(alt))
            if all_satisfied(alt):
                selected = alt
                break

        if selected is None:
            primary["avoid"] = self._avoid_meta(requested, primary, primary, candidates)
            primary["avoided_ferry"] = False
            return primary

        meta = self._avoid_meta(requested, selected, primary, candidates)
        selected["avoid"] = meta
        selected["avoided_ferry"] = bool(
            requested["ferry"]
            and meta["satisfied"]["ferry"]
            and primary.get("has_ferry")
            and not meta["selected_is_primary"]
        )
        return selected

    async def _cost_free_alternative(
        self,
        origin: LngLat,
        dest: LngLat,
        waypoints: list[LngLat] | None,
        primary: dict,
        want_traffic: bool,
        realtime: bool,
        limiter: asyncio.Semaphore | None,
    ) -> dict | None:
        """成本优先兜底：strategy=1 实测仍可能带小额收费（绕城/隧道段），
        补查 strategy=35（不走高速）；免费路线按保守 1 元/km 能耗上限折算，
        省下的高速费仍够抵多开的里程才换，否则维持原方案。"""
        toll = float(primary.get("toll_yuan") or 0.0)
        try:
            free = await self._request_driving(
                origin, dest, waypoints, 35, want_traffic, realtime, limiter
            )
        except ProviderError:
            return None
        if free.get("has_toll"):
            return None
        if int(free.get("distance_m") or 0) - int(primary.get("distance_m") or 0) > toll * 1000:
            return None
        return free

    def _route_summary(self, route: dict) -> dict:
        strategy = int(route.get("strategy") or 0)
        return {
            "strategy": strategy,
            "label": self.STRATEGY_LABELS.get(strategy, "默认"),
            "distance_m": route.get("distance_m", 0),
            "duration_s": route.get("duration_s", 0),
            "toll_yuan": route.get("toll_yuan"),
            "toll_distance_m": route.get("toll_distance_m"),
            "has_toll": bool(route.get("has_toll")),
            "has_ferry": bool(route.get("has_ferry")),
            "ferry_steps": route.get("ferry_steps") or [],
            "realtime": bool(route.get("realtime")),
        }

    def _satisfaction(self, route: dict, requested: dict) -> dict:
        return {
            "tolls": (not requested["tolls"]) or not route.get("has_toll"),
            "ferry": (not requested["ferry"]) or not route.get("has_ferry"),
            # 只有明确用「不走高速」策略返回，才能确认满足避开高速
            "highway": (not requested["highway"]) or int(route.get("strategy") or 0) == 35,
        }

    def _avoid_meta(
        self,
        requested: dict,
        selected: dict,
        primary: dict,
        candidates: list[dict],
    ) -> dict:
        satisfied = self._satisfaction(selected, requested)
        all_ok = all(satisfied[key] for key, enabled in requested.items() if enabled)
        strategy = int(selected.get("strategy") or 0)
        primary_strategy = int(primary.get("strategy") or 0)
        meta = {
            "requested": requested,
            "satisfied": satisfied,
            "all_satisfied": all_ok,
            "supported": True,
            "strategy": strategy,
            "strategy_label": self.STRATEGY_LABELS.get(strategy, "默认"),
            "primary_strategy": primary_strategy,
            "primary_label": self.STRATEGY_LABELS.get(primary_strategy, "默认"),
            "selected_is_primary": selected is primary,
            "candidates": candidates,
        }
        if selected is not primary:
            primary_summary = self._route_summary(primary)
            primary_summary["satisfied"] = self._satisfaction(primary, requested)
            meta["primary"] = primary_summary
        return meta

    async def _request_driving(
        self,
        origin: LngLat,
        dest: LngLat,
        waypoints: list[LngLat] | None,
        strategy: int,
        want_traffic: bool,
        realtime: bool,
        limiter: asyncio.Semaphore | None,
    ) -> dict:
        params = {
            "key": self.creds.get("ws_key"),
            "origin": _fmt(origin),
            "destination": _fmt(dest),
            "strategy": strategy,
            # 当前出发时即使耗时不用实时策略，也取 TMC 用于路线着色
            "show_fields": "cost,polyline" + (",tmcs" if want_traffic else ""),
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
        traffic_segments: list[dict] = []
        ferry_steps: list[dict] = []
        prev_was_ferry = False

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
                path.extend(_parse_polyline(pl))

            text = f"{step.get('road_name') or ''}|{step.get('instruction') or ''}"
            is_ferry = "轮渡" in text or "汽渡" in text
            if is_ferry:
                step_cost = step.get("cost") or {}
                info = {
                    "name": _ferry_name(step),
                    "distance_m": _to_int(step.get("step_distance")),
                    "duration_s": _to_int(step_cost.get("duration")),
                    "toll_yuan": _to_float(step_cost.get("tolls")) if step_cost.get("tolls") is not None else None,
                }
                # 高德常把一次轮渡拆成「进入轮渡」「驶离轮渡」两个相邻 step，合并为一次
                if prev_was_ferry and ferry_steps:
                    last = ferry_steps[-1]
                    last["distance_m"] += info["distance_m"]
                    last["duration_s"] += info["duration_s"]
                    if info["toll_yuan"] is not None:
                        last["toll_yuan"] = (last.get("toll_yuan") or 0.0) + info["toll_yuan"]
                    if _is_specific_ferry_name(info["name"]):
                        last["name"] = info["name"]
                else:
                    ferry_steps.append(info)
            prev_was_ferry = is_ferry

            for tmc in (step.get("tmcs") or []) if want_traffic else []:
                level = self.TMC_LEVELS.get(str(tmc.get("tmc_status") or ""))
                tmc_path = _parse_polyline(tmc.get("tmc_polyline"))
                if level and len(tmc_path) >= 2:
                    traffic_segments.append({"level": level, "path": tmc_path})
            if duration_s == 0:
                duration_s += _to_int((step.get("cost") or {}).get("duration"))
            if route_cost.get("tolls") is None:
                toll_yuan = (toll_yuan or 0.0) + _to_float((step.get("cost") or {}).get("tolls"))
                toll_distance_m += _to_int((step.get("cost") or {}).get("toll_distance"))

        if distance_m <= 0 and path:
            distance_m = int(sum(_dist(path[i], path[i + 1]) for i in range(len(path) - 1)))
        if not path:
            path = [[origin[0], origin[1]], [dest[0], dest[1]]]

        has_toll = (toll_yuan is not None and toll_yuan > 0) or (toll_yuan is None and toll_distance_m > 0)

        return {
            "distance_m": distance_m,
            "duration_s": duration_s,
            "toll_yuan": toll_yuan,
            "toll_distance_m": toll_distance_m or None,
            "path": path,
            "traffic_segments": traffic_segments or None,
            "ferry_steps": ferry_steps,
            "has_ferry": bool(ferry_steps),
            "has_toll": has_toll,
            "avoided_ferry": False,
            "strategy": strategy,
            "provider": self.id,
            "realtime": realtime,
        }

    async def geocode(self, query: str, city: str | None = None) -> list[dict]:
        data = await self._get_json_retry(self.GEOCODE, {"key": self.creds.get("ws_key"), "address": query, "city": city})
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


def _ferry_name(step: dict) -> str:
    road = str(step.get("road_name") or "")
    if "轮渡" in road or "汽渡" in road:
        return road
    instruction = str(step.get("instruction") or "")
    if "汽渡" in instruction:
        return "汽渡"
    if "轮渡" in instruction:
        return "轮渡"
    return road or "轮渡"


def _is_specific_ferry_name(name: str) -> bool:
    return "轮渡" in name or "汽渡" in name


def _parse_polyline(raw) -> list[list[float]]:
    """解析高德 polyline / tmc_polyline 的 "lng,lat;lng,lat" 串。"""
    out: list[list[float]] = []
    if not raw:
        return out
    for pair in str(raw).split(";"):
        parts = pair.split(",")
        if len(parts) == 2:
            try:
                out.append([float(parts[0]), float(parts[1])])
            except ValueError:
                pass
    return out


def _dist(a: list[float], b: list[float]) -> float:
    import math

    return math.hypot(a[0] - b[0], a[1] - b[1]) * 111000
