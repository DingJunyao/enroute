"""成本模型：能耗成本、高速费、订单净收益与评分。全部为纯函数，便于单测。

用户在设置中提供能耗参数（油耗/电耗与单价），本项目不做行情假设。
"""
from dataclasses import dataclass

DEFAULTS = {
    "vehicle_type": "fuel",        # fuel 油车 | ev 电车
    "consumption_per_100": 7.5,    # L/100km 或 kWh/100km
    "unit_price": 8.0,             # 元/L 或 元/kWh
    "toll_price_per_km": 0.45,     # 元/km，用于「仅有收费里程无金额」时的估算
    "rideshare_price_per_km": 1.2, # 元/km，参考顺风车单价（仅用于前端快捷估算）
}


def merge_settings(settings: dict | None) -> dict:
    merged = dict(DEFAULTS)
    if settings:
        merged.update({k: v for k, v in settings.items() if v is not None})
    return merged


def energy_cost_yuan(distance_m: float, settings: dict | None) -> float:
    """行驶 distance_m 的能耗成本（元）= 公里数 × 每100km能耗 × 单价 / 100。"""
    s = merge_settings(settings)
    return distance_m / 1000.0 * s["consumption_per_100"] * s["unit_price"] / 100.0


def toll_cost_yuan(route: dict, settings: dict | None) -> float | None:
    """从路线结果取高速费：优先金额，其次收费里程×单价估算，均无则 None。"""
    s = merge_settings(settings)
    tolls = route.get("toll_yuan")
    if tolls is not None:
        return float(tolls)
    toll_dist = route.get("toll_distance_m")
    if toll_dist:
        return toll_dist / 1000.0 * s["toll_price_per_km"]
    return None


def route_cost_yuan(route: dict, settings: dict | None) -> float:
    """单条路线综合成本 = 能耗 + 高速费（未知按 0）。"""
    toll = toll_cost_yuan(route, settings)
    return energy_cost_yuan(route.get("distance_m", 0), settings) + (toll or 0.0)


@dataclass
class TollBorneRule:
    driver_share: float  # 司机承担比例：0~1


def toll_borne_share(toll_option: str) -> float:
    if toll_option == "passenger_pays":
        return 0.0
    if toll_option == "share_50":
        return 0.5
    return 1.0  # driver_all


def order_economics(
    baseline: dict,
    legs: list[dict],
    revenue_yuan: float,
    toll_option: str,
    settings: dict | None,
) -> dict:
    """订单经济性核算。

    baseline: 直达路线 dict（含 distance_m/duration_s）
    legs: 接单后的三段路线 [O→P, P→D, D→F]
    返回: 绕行距离/时间、油费增量、高速费承担、净收益、每小时净收益。
    duration 已按出发时段缩放。
    """
    total_distance = sum(l.get("distance_m", 0) for l in legs)
    total_duration = sum(l.get("duration_s", 0) for l in legs)
    extra_distance = total_distance - baseline.get("distance_m", 0)
    extra_duration = total_duration - baseline.get("duration_s", 0)

    fuel_with = energy_cost_yuan(total_distance, settings)
    fuel_base = energy_cost_yuan(baseline.get("distance_m", 0), settings)
    fuel_delta = fuel_with - fuel_base

    tolls_with = sum(toll_cost_yuan(l, settings) or 0.0 for l in legs)
    tolls_base = toll_cost_yuan(baseline, settings) or 0.0
    toll_extra = max(0.0, tolls_with - tolls_base)
    borne = toll_extra * toll_borne_share(toll_option)

    net = revenue_yuan - fuel_delta - borne
    net_per_hour = net / (extra_duration / 3600.0) if extra_duration > 60 else None
    return {
        "total_distance_m": total_distance,
        "total_duration_s": total_duration,
        "extra_distance_m": extra_distance,
        "extra_duration_s": extra_duration,
        "fuel_delta_yuan": round(fuel_delta, 2),
        "toll_extra_yuan": round(toll_extra, 2),
        "toll_borne_yuan": round(borne, 2),
        "revenue_yuan": round(revenue_yuan, 2),
        "net_yuan": round(net, 2),
        "net_per_hour_yuan": round(net_per_hour, 2) if net_per_hour is not None else None,
    }


def estimate_toll_yuan(distance_m: float, settings: dict | None) -> float:
    """演示模式高速费估算：假设 8km 以外路程约 30% 为高速。"""
    s = merge_settings(settings)
    highway_m = max(0.0, distance_m - 8000.0) * 0.3
    return round(highway_m / 1000.0 * s["toll_price_per_km"], 2)
