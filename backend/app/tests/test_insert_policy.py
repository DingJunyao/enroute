"""插入行程路线策略：服务商参数映射、实时路况门控、时段路况与演示模式差异。"""
import asyncio
import datetime as _dt

from app.services import traffic
from app.services.providers.amap import AmapProvider
from app.services.providers.baidu import BaiduProvider
from app.services.providers.base import BaseProvider, Capabilities
from app.services.providers.mock import MockProvider
from app.services.providers.tencent import TencentProvider
from app.services.compare import run_insert
from app.services.routing_service import route_scaled

POLICIES = ("time", "distance", "cost")

FLAT_SETTINGS = {
    "time_factors_weekday": [1.0] * 24,
    "time_factors_weekend": [1.0] * 24,
    "ferry_headway_min": 20,
    "ferry_wait_buffer_min": 5,
}

AMAP_REPLY = {
    "status": "1",
    "route": {"paths": [{"distance": "1000", "cost": {"duration": "100", "tolls": "0", "toll_distance": "0"}, "steps": []}]},
}
BAIDU_REPLY = {"status": 0, "result": {"routes": [{"distance": 1000, "duration": 100, "steps": []}]}}
TENCENT_REPLY = {"status": 0, "result": {"routes": [{"distance": 1000, "duration": 100, "polyline": []}]}}


async def _capture_policy_params(cls, field: str, reply: dict) -> dict:
    provider = cls({"ws_key": "k", "ws_ak": "k"})
    method = "_get_json_retry" if cls is AmapProvider else "_get_json"
    params: dict = {}

    async def fake(url, p):
        params.update(p)
        return reply

    setattr(provider, method, fake)
    out = {}
    for policy in POLICIES:
        await provider.route((116.4, 39.9), (116.5, 40.0), policy=policy)
        out[policy] = params[field]
    return out


def test_provider_policy_params():
    assert asyncio.run(_capture_policy_params(AmapProvider, "strategy", AMAP_REPLY)) == {
        "time": 32,
        "distance": 2,
        "cost": 1,
    }
    assert asyncio.run(_capture_policy_params(BaiduProvider, "tactics", BAIDU_REPLY)) == {
        "time": 13,
        "distance": 12,
        "cost": 6,
    }
    assert asyncio.run(_capture_policy_params(TencentProvider, "policy", TENCENT_REPLY)) == {
        "time": "LEAST_TIME",
        "distance": "SHORT_DISTANCE",
        "cost": "LEAST_TIME,LEAST_FEE",
    }


class _TrafficProvider(BaseProvider):
    id = "traffic"
    capabilities = Capabilities(realtime_traffic=True)

    def __init__(self):
        super().__init__({})
        self.calls: list[tuple[str, bool]] = []

    async def route(self, origin, dest, *, waypoints=None, policy="time", realtime=False, include_traffic=False,
                    avoid_tolls=False, avoid_ferry=False, avoid_highway=False, limiter=None):
        self.calls.append((policy, realtime))
        return {"distance_m": 1000, "duration_s": 100, "path": [], "provider": self.id, "realtime": realtime}


def test_realtime_only_for_time_policy():
    provider = _TrafficProvider()

    async def run_all():
        for policy in POLICIES:
            await route_scaled(provider, (116.4, 39.9), (116.5, 40.0), policy=policy)

    asyncio.run(run_all())
    assert provider.calls == [("time", True), ("distance", False), ("cost", False)]


def test_amap_realtime_tmc_segments():
    provider = AmapProvider({"ws_key": "k"})
    params: dict = {}
    reply = {
        "status": "1",
        "route": {"paths": [{
            "distance": "1000",
            "cost": {"duration": "100", "tolls": "0", "toll_distance": "0"},
            "steps": [{
                "polyline": "116.4,39.9;116.5,39.91",
                "tmcs": [
                    {"tmc_status": "拥堵", "tmc_polyline": "116.4,39.9;116.45,39.905"},
                    {"tmc_status": "未知", "tmc_polyline": "116.45,39.905;116.5,39.91"},
                ],
            }],
        }]},
    }

    async def fake(url, p):
        params.update(p)
        return reply

    provider._get_json_retry = fake
    realtime = asyncio.run(provider.route((116.4, 39.9), (116.5, 39.91), realtime=True))
    assert "tmcs" in params["show_fields"]
    assert realtime["traffic_segments"] == [
        {"level": "congested", "path": [[116.4, 39.9], [116.45, 39.905]]},
    ]

    params.clear()
    static = asyncio.run(provider.route((116.4, 39.9), (116.5, 39.91), realtime=False))
    assert "tmcs" not in params["show_fields"]
    assert static["traffic_segments"] is None

    # 现在出发但走静态策略（成本/路程优先）时，仍取当前 TMC 用于着色
    params.clear()
    now_static = asyncio.run(
        provider.route((116.4, 39.9), (116.5, 39.91), realtime=False, include_traffic=True)
    )
    assert "tmcs" in params["show_fields"]
    assert now_static["realtime"] is False
    assert now_static["traffic_segments"]


def test_amap_cost_avoids_ferry():
    provider = AmapProvider({"ws_key": "k"})
    calls: list[int] = []
    ferry = {
        "status": "1",
        "route": {"paths": [{
            "distance": "1000",
            "cost": {"duration": "100", "tolls": "24", "toll_distance": "3000"},
            "steps": [{
                "polyline": "116.4,39.9;116.5,39.91",
                "road_name": "马和汽渡",
                "instruction": "沿马和汽渡行驶，驶离轮渡",
            }],
        }]},
    }
    normal = {
        "status": "1",
        "route": {"paths": [{
            "distance": "1200",
            "cost": {"duration": "90", "tolls": "40", "toll_distance": "20000"},
            "steps": [{
                "polyline": "116.4,39.9;116.5,39.91",
                "road_name": "沪蓉高速",
                "instruction": "沿沪蓉高速行驶",
            }],
        }]},
    }

    async def fake(url, p):
        calls.append(p["strategy"])
        return ferry if p["strategy"] == 1 else normal

    provider._get_json_retry = fake
    res = asyncio.run(
        provider.route((116.4, 39.9), (116.5, 39.91), policy="cost", avoid_ferry=True)
    )
    assert calls == [1, 32]
    assert res["has_ferry"] is False
    assert res["avoided_ferry"] is True
    assert res["distance_m"] == 1200
    assert res["toll_yuan"] == 40.0


def test_traffic_estimate_uses_departure_time():
    path = [[116.40, 39.90], [116.45, 39.90], [116.50, 39.90], [116.55, 39.90]]
    # 2026-11-23 周一 05:00 出发，2 小时行程跨过 06:00/07:00 早高峰
    segs = traffic.estimate(path, 7200, _dt.datetime(2026, 11, 23, 5, 0), None)
    levels = {s["level"] for s in segs}
    assert len(levels) >= 2
    assert levels <= {"smooth", "slow", "congested", "severe"}
    assert segs[0]["path"][0] == path[0]
    assert segs[-1]["path"][-1] == path[-1]


def test_traffic_prefers_realtime_segments():
    # 耗时可以是静态策略，但「现在出发」带回的 TMC 仍应优先用于着色
    route = {
        "realtime": False,
        "duration_s": 600,
        "path": [[116.4, 39.9], [116.5, 39.9]],
        "traffic_segments": [{"level": "slow", "path": [[116.4, 39.9], [116.45, 39.9]]}],
    }
    segs, source = traffic.for_route(route, _dt.datetime(2026, 11, 23, 8, 0), None)
    assert source == "realtime"
    assert segs == [{"level": "slow", "path": [[116.4, 39.9], [116.45, 39.9]]}]


def test_amap_parses_and_merges_split_ferry_steps():
    provider = AmapProvider({"ws_key": "k"})
    reply = {
        "status": "1",
        "route": {"paths": [{
            "distance": "6030",
            "cost": {"duration": "1398", "tolls": "24", "toll_distance": "3591"},
            "steps": [
                {
                    "polyline": "116.4,39.9;116.45,39.91",
                    "step_distance": "2439",
                    "road_name": "和马路",
                    "instruction": "沿和马路向东南行驶直行进入轮渡",
                    "cost": {"duration": "510", "tolls": "0", "toll_distance": "0"},
                },
                {
                    "polyline": "116.45,39.91;116.5,39.92",
                    "step_distance": "3591",
                    "road_name": "马和汽渡",
                    "instruction": "沿马和汽渡向东南行驶直行驶离轮渡",
                    "cost": {"duration": "888", "tolls": "24", "toll_distance": "3591"},
                },
            ],
        }]},
    }

    async def fake(url, p):
        return reply

    provider._get_json_retry = fake
    res = asyncio.run(provider.route((116.4, 39.9), (116.5, 39.92), policy="time"))
    assert res["has_ferry"] is True
    assert res["has_toll"] is True
    assert len(res["ferry_steps"]) == 1
    step = res["ferry_steps"][0]
    assert step["name"] == "马和汽渡"
    assert step["distance_m"] == 6030
    assert step["duration_s"] == 1398
    assert step["toll_yuan"] == 24.0


def test_amap_combined_avoid_reports_unsatisfied_when_no_full_solution():
    provider = AmapProvider({"ws_key": "k"})
    calls: list[int] = []
    primary = {
        "status": "1",
        "route": {"paths": [{
            "distance": "1000",
            "cost": {"duration": "100", "tolls": "10", "toll_distance": "500"},
            "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "城市路", "instruction": "城市道路"}],
        }]},
    }
    highway_ferry = {
        "status": "1",
        "route": {"paths": [{
            "distance": "800",
            "cost": {"duration": "90", "tolls": "24", "toll_distance": "3000"},
            "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "马和汽渡", "instruction": "驶离轮渡"}],
        }]},
    }
    highway_only = {
        "status": "1",
        "route": {"paths": [{
            "distance": "1200",
            "cost": {"duration": "80", "tolls": "40", "toll_distance": "20000"},
            "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "沪蓉高速", "instruction": "高速行驶"}],
        }]},
    }

    async def fake(url, p):
        calls.append(p["strategy"])
        if p["strategy"] == 1:
            return primary
        if p["strategy"] == 35:
            return highway_ferry
        return highway_only

    provider._get_json_retry = fake
    res = asyncio.run(
        provider.route(
            (116.4, 39.9), (116.5, 39.91), policy="cost",
            avoid_highway=True, avoid_ferry=True,
        )
    )
    assert calls == [1, 35, 32]  # 主方案 + 最多 2 个候选
    assert res["strategy"] == 1  # 无完全满足方案时保留主方案
    avoid = res["avoid"]
    assert avoid["all_satisfied"] is False
    assert avoid["satisfied"] == {"tolls": True, "ferry": True, "highway": False}
    assert [c["strategy"] for c in avoid["candidates"]] == [1, 35, 32]
    assert all("satisfied" in c for c in avoid["candidates"])


def test_amap_avoid_tolls_selects_low_toll_candidate():
    provider = AmapProvider({"ws_key": "k"})
    calls: list[int] = []

    async def fake(url, p):
        calls.append(p["strategy"])
        toll = "30" if p["strategy"] == 1 else "0"
        return {
            "status": "1",
            "route": {"paths": [{
                "distance": "1000",
                "cost": {"duration": "100", "tolls": toll, "toll_distance": "1000"},
                "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "普通道路", "instruction": "直行"}],
            }]},
        }

    provider._get_json_retry = fake
    res = asyncio.run(provider.route((116.4, 39.9), (116.5, 39.91), policy="cost", avoid_tolls=True))
    assert calls == [1, 35]
    assert res["strategy"] == 35
    assert res["avoid"]["all_satisfied"] is True
    assert res["avoid"]["satisfied"]["tolls"] is True


def test_route_scaled_applies_ferry_wait_and_avoid_tradeoff():
    provider = AmapProvider({"ws_key": "k"})

    async def fake(url, p):
        if p["strategy"] == 1:
            return {
                "status": "1",
                "route": {"paths": [{
                    "distance": "1000",
                    "cost": {"duration": "600", "tolls": "24", "toll_distance": "3000"},
                    "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "马和汽渡", "instruction": "驶离轮渡"}],
                }]},
            }
        return {
            "status": "1",
            "route": {"paths": [{
                "distance": "1200",
                "cost": {"duration": "900", "tolls": "0", "toll_distance": "0"},
                "steps": [{"polyline": "116.4,39.9;116.5,39.91", "road_name": "普通道路", "instruction": "直行"}],
            }]},
        }

    provider._get_json_retry = fake
    res = asyncio.run(
        route_scaled(
            provider, (116.4, 39.9), (116.5, 39.91),
            policy="cost", depart_at="2026-11-23T08:00:00",
            settings=FLAT_SETTINGS, avoid_ferry=True,
        )
    )
    assert res["distance_m"] == 1200
    assert res["duration_drive_s"] == 900
    assert res["duration_s"] == 900          # 非轮渡方案，无等待
    assert res["avoid"]["all_satisfied"] is True
    tradeoff = res["avoid_tradeoff"]
    assert tradeoff["distance_m"] == 200
    assert tradeoff["duration_s"] == -600    # 主方案 600 驾驶 + 900 等待
    assert tradeoff["duration_max_s"] == -1200
    assert tradeoff["cost_yuan"] < 0


class _FerryProvider(BaseProvider):
    id = "ferrytest"
    capabilities = Capabilities()

    async def route(self, origin, dest, *, waypoints=None, policy="time", realtime=False, include_traffic=False,
                    avoid_tolls=False, avoid_ferry=False, avoid_highway=False, limiter=None):
        return {
            "distance_m": 1000,
            "duration_s": 600,
            "toll_yuan": 0.0,
            "toll_distance_m": None,
            "path": [[origin[0], origin[1]], [dest[0], dest[1]]],
            "ferry_steps": [{"name": "测试轮渡", "distance_m": 5000, "duration_s": 1200, "toll_yuan": 0.0}],
            "has_ferry": True,
            "has_toll": False,
            "strategy": 32,
            "provider": self.id,
            "realtime": False,
        }


def test_insert_durations_include_ferry_wait_and_max():
    provider = _FerryProvider()
    origin = {"name": "起点", "lng": 116.40, "lat": 39.90}
    dest = {"name": "终点", "lng": 116.55, "lat": 39.95}
    waypoints = [
        {"name": "途经1", "lng": 116.45, "lat": 39.92},
        {"name": "途经2", "lng": 116.50, "lat": 39.93},
    ]
    result = asyncio.run(
        run_insert(
            provider, None, origin, dest, "2026-11-23T08:00:00", waypoints,
            FLAT_SETTINGS, policy="time",
        )
    )
    baseline = result["baseline"]
    assert baseline["duration_drive_s"] == 600
    assert baseline["duration_s"] == 1500
    assert baseline["duration_max_s"] == 2100
    assert baseline["ferry_wait_s"] == 900
    assert baseline["ferry_wait_max_s"] == 1500
    assert baseline["ferry_count"] == 1
    assert len(result["segments"]) == 3
    assert all(s["duration_s"] == 1500 and s["duration_max_s"] == 2100 for s in result["segments"])
    assert result["inserted"]["duration_s"] == 4500
    assert result["inserted"]["duration_max_s"] == 6300
    assert result["inserted"]["ferry_count"] == 3
    assert result["inserted"]["ferry_names"] == ["测试轮渡"]
    assert result["deltas"]["duration_max_s"] == 6300 - 2100


def test_mock_policy_changes_route():
    provider = MockProvider()
    origin, dest = (116.4, 39.9), (116.55, 39.95)

    async def run_all():
        return [await provider.route(origin, dest, policy=p) for p in POLICIES]

    time_route, distance_route, cost_route = asyncio.run(run_all())
    assert distance_route["distance_m"] < time_route["distance_m"]
    assert cost_route["distance_m"] > time_route["distance_m"]
    assert cost_route["toll_yuan"] == 0


def test_insert_supports_per_segment_policies():
    provider = MockProvider()
    origin = {"name": "起点", "lng": 116.40, "lat": 39.90}
    dest = {"name": "终点", "lng": 116.55, "lat": 39.95}
    waypoints = [{"name": "途经1", "lng": 116.45, "lat": 39.92}, {"name": "途经2", "lng": 116.50, "lat": 39.93}]

    result = asyncio.run(
        run_insert(
            provider, None, origin, dest, None, waypoints, None,
            policy="time", segment_policies=["distance", "cost", "time"],
        )
    )

    assert result["policy"] == "time"  # 直达路线
    assert result["segment_policies"] == ["distance", "cost", "time"]
    assert [s["policy"] for s in result["segments"]] == ["distance", "cost", "time"]
    assert result["inserted"]["distance_m"] == sum(s["distance_m"] for s in result["segments"])
    assert result["inserted"]["duration_s"] == sum(s["duration_s"] for s in result["segments"])
    assert result["deltas"]["distance_m"] == result["inserted"]["distance_m"] - result["baseline"]["distance_m"]
    assert all("cost_yuan" in s and "fuel_yuan" in s and "toll_cost_yuan" in s for s in result["segments"])
    assert abs(sum(s["cost_yuan"] for s in result["segments"]) - result["inserted"]["cost_yuan"]) < 0.05
    assert all(s["traffic"] for s in result["segments"])
    assert all(s["traffic_source"] == "estimated" for s in result["segments"])
    assert result["inserted"]["traffic"]
    assert result["inserted"]["traffic_source"] == "estimated"
    assert result["baseline"]["traffic"]
    assert result["baseline"]["traffic_source"] == "estimated"
    assert result["baseline"]["has_ferry"] is False
