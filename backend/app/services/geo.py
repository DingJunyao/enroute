"""球面几何工具：距离、方位角、目标点。坐标口径 GCJ02（在小尺度上视作球面经纬度）。"""
import math

EARTH_R = 6371000.0  # 米


def haversine_m(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    """两经纬度点球面距离（米）。p=(lng, lat)。"""
    lng1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lng2, lat2 = math.radians(p2[0]), math.radians(p2[1])
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def bearing_deg(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    """p1 → p2 的初始方位角（0-360，正北为 0）。"""
    lng1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lng2, lat2 = math.radians(p2[0]), math.radians(p2[1])
    dlng = lng2 - lng1
    x = math.sin(dlng) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlng)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def destination_point(origin: tuple[float, float], bearing: float, dist_m: float) -> tuple[float, float]:
    """从 origin 沿方位角 bearing 走 dist_m 后的点。"""
    lng1, lat1 = math.radians(origin[0]), math.radians(origin[1])
    brg = math.radians(bearing)
    dr = dist_m / EARTH_R
    lat2 = math.asin(math.sin(lat1) * math.cos(dr) + math.cos(lat1) * math.sin(dr) * math.cos(brg))
    lng2 = lng1 + math.atan2(
        math.sin(brg) * math.sin(dr) * math.cos(lat1),
        math.cos(dr) - math.sin(lat1) * math.sin(lat2),
    )
    return normalize_lng(math.degrees(lng2)), math.degrees(lat2)


def normalize_lng(lng: float) -> float:
    """归一化到 [-180, 180)。"""
    return (lng + 180.0) % 360.0 - 180.0
