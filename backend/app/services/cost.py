"""成本模型：行车成本（能耗/全成本两档维度）、高速费、订单净收益与评分。全部为纯函数，便于单测。

用户在设置中提供成本参数，本项目不做行情假设：
- 能耗维度：油耗/电耗 × 单价，或直接维护每公里能耗成本（前端据此反推油耗/单价）；
- 全成本维度：每公里总用车成本（含能耗、维保、折旧、保险等）。
高速费始终按导航结果取值（金额优先，收费里程×单价估算兜底）。
"""
from dataclasses import dataclass

DEFAULTS = {
    "vehicle_type": "fuel",        # fuel 油车 | ev 电车
    "consumption_per_100": 7.5,    # L/100km 或 kWh/100km
    "unit_price": 8.0,             # 元/L 或 元/kWh
    "cost_dim": "energy",          # energy 仅能耗 | total 全成本（每公里总用车成本）
    "cost_per_km_total": 1.0,      # 元/km，能耗+维保+折旧+保险等综合
    "toll_price_per_km": 0.45,     # 元/km，用于「仅有收费里程无金额」时的估算
    "rideshare_price_per_km": 1.2, # 元/km，参考顺风车单价（仅用于前端快捷估算）
}


def merge_settings(settings: dict | None) -> dict:
    merged = dict(DEFAULTS)
    if settings:
        merged.update({k: v for k, v in settings.items() if v is not None})
    return merged


def energy_cost_per_km(settings: dict | None) -> float:
    """每公里能耗成本（元/km）= 每100km能耗 × 单价 / 100。"""
    s = merge_settings(settings)
    return float(s["consumption_per_100"]) * float(s["unit_price"]) / 100.0


def derive_consumption_per_100(energy_per_km: float, unit_price: float) -> float | None:
    """已知每公里能耗成本与单价，反推每100km能耗；单价为 0 时无法反推。"""
    if unit_price <= 0:
        return None
    return energy_per_km * 100.0 / unit_price


def derive_unit_price(energy_per_km: float, consumption_per_100: float) -> float | None:
    """已知每公里能耗成本与能耗，反推单价；能耗为 0 时无法反推。"""
    if consumption_per_100 <= 0:
        return None
    return energy_per_km * 100.0 / consumption_per_100


def cost_per_km(settings: dict | None) -> float:
    """每公里行车成本（元/km），按所选计算维度取数。"""
    s = merge_settings(settings)
    if s.get("cost_dim") == "total":
        return float(s.get("cost_per_km_total") or 0.0)
    return energy_cost_per_km(s)


def travel_cost_yuan(distance_m: float, settings: dict | None) -> float:
    """行驶 distance_m 的行车成本（元）= 公里数 × 每公里成本（按维度）。"""
    return distance_m / 1000.0 * cost_per_km(settings)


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
    """单条路线综合成本 = 行车成本（按维度）+ 高速费（未知按 0）。"""
    toll = toll_cost_yuan(route, settings)
    return travel_cost_yuan(route.get("distance_m", 0), settings) + (toll or 0.0)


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
    passenger_leg_index: int | None = 1,
) -> dict:
    """订单经济性核算。

    baseline: 直达路线 dict（含 distance_m/duration_s）
    legs: 接单后的三段路线 [O→P, P→D, D→F]
    passenger_leg_index: 载客段下标（默认 1）。乘客只承担自己这段的高速费，
        司机自己绕去接/送完回家的路费仍由司机承担；不同策略下三段可能
        分别选到收费/免费路线，按段归属才不会把司机的路费算成乘客出。
    返回: 绕行距离/时间、行车成本增量（按所选维度）、高速费承担、净收益、每小时净收益。
    duration 已按出发时段缩放。
    """
    total_distance = sum(l.get("distance_m", 0) for l in legs)
    total_duration = sum(l.get("duration_s", 0) for l in legs)
    extra_distance = total_distance - baseline.get("distance_m", 0)
    extra_duration = total_duration - baseline.get("duration_s", 0)

    fuel_with = travel_cost_yuan(total_distance, settings)
    fuel_base = travel_cost_yuan(baseline.get("distance_m", 0), settings)
    fuel_delta = fuel_with - fuel_base

    tolls_with = sum(toll_cost_yuan(l, settings) or 0.0 for l in legs)
    tolls_base = toll_cost_yuan(baseline, settings) or 0.0
    toll_delta = tolls_with - tolls_base  # 可为负：接单后少走路费

    passenger_toll = 0.0
    if passenger_leg_index is not None and 0 <= passenger_leg_index < len(legs):
        passenger_toll = toll_cost_yuan(legs[passenger_leg_index], settings) or 0.0
    # 乘客承担比例：passenger_pays→1，share_50→0.5，driver_all→0
    passenger_share = 1.0 - toll_borne_share(toll_option)
    passenger_born = passenger_toll * passenger_share
    driver_toll_delta = toll_delta - passenger_born

    # 净收益相对「原计划出行」：油费增量 + 司机实际多承担的路费
    # （少走的路费会作为节省计入；乘客承担的部分从司机成本中扣除）
    net = revenue_yuan - fuel_delta - driver_toll_delta
    net_per_hour = net / (extra_duration / 3600.0) if extra_duration > 60 else None
    return {
        "total_distance_m": total_distance,
        "total_duration_s": total_duration,
        "extra_distance_m": extra_distance,
        "extra_duration_s": extra_duration,
        "total_fuel_yuan": round(fuel_with, 2),
        "total_toll_yuan": round(tolls_with, 2),
        "total_cost_yuan": round(fuel_with + tolls_with, 2),
        "fuel_delta_yuan": round(fuel_delta, 2),
        "toll_delta_yuan": round(toll_delta, 2),
        "toll_extra_yuan": round(max(0.0, toll_delta), 2),
        "toll_borne_yuan": round(max(0.0, driver_toll_delta), 2),
        "toll_saving_yuan": round(max(0.0, -driver_toll_delta), 2),
        "toll_passenger_yuan": round(passenger_born, 2),
        "revenue_yuan": round(revenue_yuan, 2),
        "net_yuan": round(net, 2),
        "net_per_hour_yuan": round(net_per_hour, 2) if net_per_hour is not None else None,
    }


def estimate_toll_yuan(distance_m: float, settings: dict | None) -> float:
    """演示模式高速费估算：假设 8km 以外路程约 30% 为高速。"""
    s = merge_settings(settings)
    highway_m = max(0.0, distance_m - 8000.0) * 0.3
    return round(highway_m / 1000.0 * s["toll_price_per_km"], 2)
