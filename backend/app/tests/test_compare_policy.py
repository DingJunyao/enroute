"""订单对比分段策略：默认按高速费承担方式、手动覆盖、各段实际传给服务商的策略。"""
import asyncio

from app.services.compare import (
    default_order_policy,
    resolve_order_policy,
    run_compare,
)
from app.services.providers.base import BaseProvider, Capabilities, ProviderError


class _RecordingProvider(BaseProvider):
    id = "recording"
    capabilities = Capabilities()

    def __init__(self):
        super().__init__({})
        self.calls: list[dict] = []

    async def route(self, origin, dest, *, waypoints=None, policy="time", realtime=False, include_traffic=False,
                    avoid_tolls=False, avoid_ferry=False, avoid_highway=False, limiter=None):
        self.calls.append({"origin": origin, "dest": dest, "policy": policy, "realtime": realtime})
        return {
            "distance_m": 10_000,
            "duration_s": 600,
            "toll_yuan": 10.0 if policy == "time" else 0.0,
            "path": [[origin[0], origin[1]], [dest[0], dest[1]]],
            "provider": self.id,
            "realtime": realtime,
        }


def _order(oid: int, toll_option: str, policy: str = "auto", deadline: str | None = None) -> dict:
    return {
        "id": oid,
        "name": f"订单{oid}",
        "mode": "exclusive",
        "revenue": 50,
        "toll_option": toll_option,
        "deadline": deadline,
        "policy": policy,
        "pickup": {"name": f"上{oid}", "lng": 118.6, "lat": 31.8},
        "dropoff": {"name": f"下{oid}", "lng": 118.7, "lat": 31.9},
    }


ORIGIN = {"name": "公司", "lng": 118.5, "lat": 31.7}
DEST = {"name": "家", "lng": 118.8, "lat": 32.0}
PICKUP = (118.6, 31.8)
# 固定时段系数为 1，测试里只验证时间语义，不受早晚高峰缩放影响
FLAT_SETTINGS = {
    "time_factors_weekday": [1.0] * 24,
    "time_factors_weekend": [1.0] * 24,
}


class _DeadlineProvider(BaseProvider):
    """首段固定时长，其余段很长：用来验证截止只看到达上车点。"""

    id = "deadline"
    capabilities = Capabilities()

    def __init__(self, leg1_s: int, other_s: int = 7200, ferry: bool = False):
        super().__init__({})
        self.leg1_s = leg1_s
        self.other_s = other_s
        self.ferry = ferry

    async def route(self, origin, dest, *, waypoints=None, policy="time", realtime=False, include_traffic=False,
                    avoid_tolls=False, avoid_ferry=False, avoid_highway=False, limiter=None):
        duration = self.leg1_s if dest == PICKUP else self.other_s
        ferry_steps = [{"name": "测试轮渡", "distance_m": 5000, "duration_s": 1200, "toll_yuan": 0.0}] if self.ferry else []
        return {
            "distance_m": 1000,
            "duration_s": duration,
            "toll_yuan": 0.0,
            "path": [[origin[0], origin[1]], [dest[0], dest[1]]],
            "ferry_steps": ferry_steps,
            "has_ferry": bool(ferry_steps),
            "has_toll": False,
            "provider": self.id,
            "realtime": realtime,
        }


def test_default_order_policy_by_toll_option():
    assert default_order_policy("passenger_pays") == "time"
    assert default_order_policy("share_50") == "cost"
    assert default_order_policy("driver_all") == "cost"
    assert default_order_policy(None) == "cost"


def test_manual_policy_overrides_default():
    assert resolve_order_policy("driver_all", "auto") == "cost"
    assert resolve_order_policy("driver_all", "") == "cost"
    assert resolve_order_policy("passenger_pays", "distance") == "distance"
    assert resolve_order_policy("share_50", "time") == "time"


def test_compare_applies_per_leg_policies_and_toll_ownership():
    provider = _RecordingProvider()
    orders = [
        _order(1, "driver_all"),
        _order(2, "passenger_pays"),
        _order(3, "share_50"),
        _order(4, "share_50", policy="time"),
        _order(5, "driver_all", policy="time"),
    ]

    result = asyncio.run(
        run_compare(
            provider, None, ORIGIN, DEST, None, orders, None,
            baseline_policy="cost",
            pickup_leg_policy="distance",
            final_leg_policy="cost",
        )
    )

    # 原计划先按原计划策略规划
    assert result["baseline"]["policy"] == "cost"
    assert provider.calls[0]["policy"] == "cost"
    assert result["baseline"]["toll_cost_yuan"] == 0.0
    assert result["policies"] == {"baseline": "cost", "pickup": "distance", "final": "cost"}

    rows = {row["id"]: row for row in result["results"]}
    expected = {
        1: ("cost", "auto"),          # 司机全担 → 默认成本
        2: ("time", "auto"),          # 乘客全担 → 默认时间
        3: ("cost", "auto"),          # 对半分担 → 默认成本
        4: ("time", "manual"),        # 手动时间
        5: ("time", "manual"),        # 手动时间
    }
    for oid, (policy, source) in expected.items():
        row = rows[oid]
        assert row["policy"] == policy
        assert row["policy_source"] == source
        assert [leg["policy"] for leg in row["legs"]] == ["distance", policy, "cost"]

        # 三段都真实规划了，最后一段回到原终点「家」
        assert all(len(leg["path"]) == 2 for leg in row["legs"])
        assert row["legs"][-1]["label"].endswith("家")
        assert row["legs"][0]["label"].startswith("公司 →")
        assert row["total_distance_m"] == 30_000

    # 高速费归属：乘客只承担载客段；司机自己的两段即使收费也不由乘客出
    assert rows[2]["toll_borne_yuan"] == 0.0
    assert rows[2]["toll_passenger_yuan"] == 10.0
    assert rows[4]["toll_borne_yuan"] == 5.0
    assert rows[4]["toll_passenger_yuan"] == 5.0
    assert rows[5]["toll_borne_yuan"] == 10.0
    assert rows[5]["toll_passenger_yuan"] == 0.0


def test_order_route_error_isolated_to_that_order():
    """单个订单规划失败（如限流重试后仍超限）只标记该单，不拖垮整单对比。"""

    class _FlakyProvider(_RecordingProvider):
        async def route(self, origin, dest, **kwargs):
            if dest == (119.6, 31.8):  # 订单 2 的上车点
                raise ProviderError("amap", "CUQPS_HAS_EXCEEDED_THE_LIMIT (infocode=10020)")
            return await super().route(origin, dest, **kwargs)

    orders = [
        _order(1, "driver_all"),
        {**_order(2, "driver_all"), "pickup": {"name": "上2", "lng": 119.6, "lat": 31.8}},
    ]
    result = asyncio.run(
        run_compare(_FlakyProvider(), None, ORIGIN, DEST, None, orders, None)
    )
    rows = {row["id"]: row for row in result["results"]}
    assert not rows[1].get("error")
    assert [leg["policy"] for leg in rows[1]["legs"]] == ["cost", "cost", "cost"]
    assert "CUQPS" in rows[2]["error"]
    assert rows[2]["feasible"] is False


def test_compare_leg_cost_fields():
    provider = _RecordingProvider()
    result = asyncio.run(
        run_compare(
            provider, None, {"name": "", "lng": 118.5, "lat": 31.7}, {"lng": 118.8, "lat": 32.0}, None,
            [_order(1, "driver_all")], None,
            baseline_policy="cost", pickup_leg_policy="cost", final_leg_policy="cost",
        )
    )
    row = result["results"][0]
    for leg in row["legs"]:
        assert leg["cost_yuan"] == leg["fuel_yuan"] + leg["toll_cost_yuan"]
    assert row["legs"][-1]["label"].endswith("终点")  # 未命名的终点也有明确标签
    assert row["total_cost_yuan"] == sum(leg["cost_yuan"] for leg in row["legs"])


def test_deadline_only_constrains_pickup_arrival():
    # 首段 10 分钟，18:10 到上车点；后面载客+送完各 2 小时，但截止只看上车点
    provider = _DeadlineProvider(leg1_s=600, other_s=7200)
    result = asyncio.run(
        run_compare(
            provider, None, ORIGIN, DEST, "2026-11-23T18:00:00",
            [_order(1, "driver_all", deadline="18:10")], FLAT_SETTINGS,
            baseline_policy="cost", pickup_leg_policy="cost", final_leg_policy="cost",
        )
    )
    row = result["results"][0]
    assert row["feasible"] is True
    assert row["arrival_delta_s"] == 0
    assert row["eta_pickup"] == "2026-11-23T18:10:00"
    assert row["latest_depart"] == "2026-11-23T18:00:00"
    assert row["total_duration_s"] > 4 * 3600  # 全程远长于截止，但不影响接客可行性


def test_same_point_pickup_at_deadline_is_feasible():
    # 上车点就在起点：耗时 1 秒不应被判成来不及
    provider = _DeadlineProvider(leg1_s=1)
    result = asyncio.run(
        run_compare(
            provider, None, ORIGIN, DEST, "2026-11-23T18:00:00",
            [_order(1, "driver_all", deadline="18:00")], FLAT_SETTINGS,
            baseline_policy="cost", pickup_leg_policy="cost", final_leg_policy="cost",
        )
    )
    row = result["results"][0]
    assert row["feasible"] is True
    assert row["arrival_delta_s"] == 1
    assert row["latest_depart"] == "2026-11-23T18:00:00"
    assert row["eta_pickup"] == "2026-11-23T18:00:01"


def test_genuinely_late_arrival_is_infeasible():
    provider = _DeadlineProvider(leg1_s=120)
    result = asyncio.run(
        run_compare(
            provider, None, ORIGIN, DEST, "2026-11-23T18:00:00",
            [_order(1, "driver_all", deadline="18:00")], FLAT_SETTINGS,
            baseline_policy="cost", pickup_leg_policy="cost", final_leg_policy="cost",
        )
    )
    row = result["results"][0]
    assert row["feasible"] is False
    assert row["arrival_delta_s"] == 120
    assert row["latest_depart"] == "2026-11-23T17:58:00"


def test_ferry_wait_creates_deadline_risk_and_safe_departure():
    settings = {
        **FLAT_SETTINGS,
        "ferry_headway_min": 20,
        "ferry_wait_buffer_min": 5,
    }
    provider = _DeadlineProvider(leg1_s=600, ferry=True)
    result = asyncio.run(
        run_compare(
            provider, None, ORIGIN, DEST, "2026-11-23T18:00:00",
            [_order(1, "driver_all", deadline="18:25")], settings,
            baseline_policy="cost", pickup_leg_policy="cost", final_leg_policy="cost",
        )
    )
    row = result["results"][0]
    leg1 = row["legs"][0]
    # 600s 驾驶 + 期望 900s 等待 = 18:25；最坏 +1500s = 18:35
    assert leg1["duration_drive_s"] == 600
    assert leg1["duration_s"] == 1500
    assert leg1["duration_max_s"] == 2100
    assert leg1["ferry_wait_s"] == 900
    assert leg1["ferry_wait_max_s"] == 1500
    assert row["eta_pickup"] == "2026-11-23T18:25:00"
    assert row["eta_pickup_max"] == "2026-11-23T18:35:00"
    assert row["feasible"] is True
    assert row["deadline_risk"] is True
    assert row["latest_depart"] == "2026-11-23T18:00:00"
    assert row["latest_depart_safe"] == "2026-11-23T17:50:00"
