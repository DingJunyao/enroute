"""时段模型测试。"""
import datetime as dt

from app.services import time_model


def test_weekday_peak_evening():
    # 2026-11-23 是周一，18 点晚高峰 1.4
    d = dt.datetime(2026, 11, 23, 18, 0)
    assert time_model.factor_at(d, None) == 1.4


def test_weekday_morning_peak():
    d = dt.datetime(2026, 11, 23, 7, 30)
    assert time_model.factor_at(d, None) == 1.35


def test_weekend_no_sharp_peak():
    # 2026-11-28 是周六
    d = dt.datetime(2026, 11, 28, 18, 0)
    assert time_model.factor_at(d, None) == time_model.DEFAULT_WEEKEND[18]
    assert time_model.factor_at(d, None) < 1.4


def test_custom_table():
    table = [1.0] * 24
    table[9] = 2.0
    d = dt.datetime(2026, 11, 23, 9, 0)
    assert time_model.factor_at(d, {"time_factors_weekday": table}) == 2.0


def test_scale_duration_monotonic():
    base = 1000
    off_peak = time_model.scale_duration(base, dt.datetime(2026, 11, 23, 12, 0), None)
    peak = time_model.scale_duration(base, dt.datetime(2026, 11, 23, 18, 0), None)
    assert off_peak == base
    assert peak > base
