"""成本模型测试。"""
from app.services import cost


def test_energy_cost_linear():
    s = {"consumption_per_100": 7.5, "unit_price": 8.0}
    # 100km × 7.5L/100km × 8元/L = 60 元
    assert cost.energy_cost_yuan(100_000, s) == 60.0
    assert cost.energy_cost_yuan(0, s) == 0.0


def test_energy_cost_default_settings():
    v = cost.energy_cost_yuan(10_000, None)  # 10km
    assert abs(v - 7.5 * 8.0 / 10) < 1e-6


def test_toll_cost_priority_amount_over_distance():
    route = {"toll_yuan": 12.5, "toll_distance_m": 30000}
    assert cost.toll_cost_yuan(route, None) == 12.5


def test_toll_cost_estimate_from_distance():
    route = {"toll_distance_m": 20000}
    # 20km × 0.45 元/km = 9 元
    assert cost.toll_cost_yuan(route, None) == 9.0


def test_toll_cost_unknown_returns_none():
    assert cost.toll_cost_yuan({"distance_m": 1000}, None) is None


def _route(distance_m, duration_s, toll_yuan=None):
    return {"distance_m": distance_m, "duration_s": duration_s, "toll_yuan": toll_yuan}


def test_order_economics_basic():
    baseline = _route(20000, 1200, toll_yuan=0)
    legs = [_route(6000, 420), _route(9000, 600, toll_yuan=8), _route(14000, 800)]
    econ = cost.order_economics(baseline, legs, revenue_yuan=60, toll_option="driver_all", settings=None)
    assert econ["total_distance_m"] == 29000
    assert econ["extra_distance_m"] == 9000
    assert econ["extra_duration_s"] == 620
    # 油费增量 = 29km×0.6元/km − 20km×0.6元/km = 5.4
    assert abs(econ["fuel_delta_yuan"] - 5.4) < 1e-6
    # 高速费增量 8 元，司机全担
    assert econ["toll_borne_yuan"] == 8.0
    assert abs(econ["net_yuan"] - (60 - 5.4 - 8.0)) < 1e-6
    assert econ["net_per_hour_yuan"] is not None


def test_order_economics_share_and_passenger_pay():
    baseline = _route(20000, 1200)
    legs = [_route(5000, 300), _route(8000, 500, toll_yuan=10), _route(10000, 600)]
    share = cost.order_economics(baseline, legs, 50, "share_50", None)
    assert abs(share["toll_borne_yuan"] - 5.0) < 1e-6
    passenger = cost.order_economics(baseline, legs, 50, "passenger_pays", None)
    assert passenger["toll_borne_yuan"] == 0.0


def test_order_economics_short_extra_time_no_per_hour():
    baseline = _route(20000, 1200)
    legs = [_route(100, 30), _route(100, 30), _route(0, 0)]
    econ = cost.order_economics(baseline, legs, 30, "driver_all", None)
    assert econ["net_per_hour_yuan"] is None  # 绕行时间 ≤ 60s 不给每小时收益


def test_mock_toll_estimate():
    assert cost.estimate_toll_yuan(5000, None) == 0.0
    v = cost.estimate_toll_yuan(28000, None)  # (28-8)km × 30% × 0.45
    assert abs(v - 20 * 0.3 * 0.45) < 1e-6
