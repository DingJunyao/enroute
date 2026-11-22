"""坐标转换测试。"""
from app.services.coord_transform import bd09_to_gcj02, convert, gcj02_to_bd09, gcj02_to_wgs84, wgs84_to_gcj02

# 北京天安门附近（WGS84 近似值）
LNG, LAT = 116.391, 39.907


def test_gcj_wgs_roundtrip():
    gcj = wgs84_to_gcj02(LNG, LAT)
    wgs = gcj02_to_wgs84(*gcj)
    # GCJ↔WGS 为近似逆变换，往返误差应在米级（<1e-4 度）
    assert abs(wgs[0] - LNG) < 1e-4
    assert abs(wgs[1] - LAT) < 1e-4
    # GCJ02 与 WGS84 差异应在百米内（约 0.002~0.006 度）
    assert 0.001 < abs(gcj[0] - LNG) < 0.01


def test_gcj_bd09_roundtrip():
    bd = gcj02_to_bd09(LNG, LAT)
    gcj = bd09_to_gcj02(*bd)
    # BD09↔GCJ02 逆变换为业界通用近似式，往返误差 ~2e-4~7e-4 度（20~70 米），可接受
    assert abs(gcj[0] - LNG) < 1e-3
    assert abs(gcj[1] - LAT) < 1e-3
    assert 0.005 < abs(bd[0] - LNG) < 0.008  # BD09 偏移约 +0.006 度量级


def test_convert_entrypoint():
    lng, lat = convert(LNG, LAT, "wgs84", "gcj02")
    lng2, lat2 = convert(lng, lat, "gcj02", "bd09")
    lng3, lat3 = convert(lng2, lat2, "bd09", "wgs84")
    assert abs(lng3 - LNG) < 2e-3  # 两段转换累积误差
    assert abs(lat3 - LAT) < 2e-3


def test_out_of_china_passthrough():
    # 纽约坐标，不做偏移
    lng, lat = wgs84_to_gcj02(-74.006, 40.713)
    assert lng == -74.006 and lat == 40.713
