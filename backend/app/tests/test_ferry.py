"""轮渡等待模型：期望/最坏等待与等待叠加。"""
from app.services import ferry

SETTINGS = {
    "ferry_headway_min": 20,
    "ferry_wait_buffer_min": 5,
}


def test_wait_range_single_and_multiple_crossings():
    one = ferry.wait_range([{"name": "马和汽渡"}], SETTINGS)
    assert one["count"] == 1
    assert one["expected_s"] == 900      # 20/2 + 5 分钟
    assert one["max_s"] == 1500          # 20 + 5 分钟
    assert one["names"] == ["马和汽渡"]

    two = ferry.wait_range([{"name": "A"}, {"name": "B"}], SETTINGS)
    assert two["count"] == 2
    assert two["expected_s"] == 1800
    assert two["max_s"] == 3000
    assert two["names"] == ["A", "B"]


def test_wait_range_disabled_with_zero_headway():
    out = ferry.wait_range([{"name": "A"}], {"ferry_headway_min": 0, "ferry_wait_buffer_min": 5})
    assert out["expected_s"] == 0
    assert out["max_s"] == 0


def test_apply_wait_sets_expected_and_max_and_is_idempotent():
    route = {"duration_s": 600, "ferry_steps": [{"name": "马和汽渡"}], "has_ferry": True}
    out = ferry.apply_wait(route, SETTINGS)
    assert out["duration_drive_s"] == 600
    assert out["duration_s"] == 1500
    assert out["duration_max_s"] == 2100
    assert out["ferry_wait_s"] == 900
    assert out["ferry_wait_max_s"] == 1500
    assert out["ferry_count"] == 1
    assert out["ferry_names"] == ["马和汽渡"]

    again = ferry.apply_wait(out, SETTINGS)
    assert again["duration_s"] == 1500
    assert again["duration_max_s"] == 2100


def test_apply_wait_without_ferry():
    out = ferry.apply_wait({"duration_s": 600}, SETTINGS)
    assert out["duration_s"] == 600
    assert out["duration_max_s"] == 600
    assert out["ferry_wait_s"] == 0
    assert out["ferry_count"] == 0
