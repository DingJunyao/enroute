"""请求体 Pydantic 模型。"""
from typing import Literal

from pydantic import BaseModel, Field


class PointIn(BaseModel):
    name: str = ""
    lng: float | None = None
    lat: float | None = None


class AvoidOptionsIn(BaseModel):
    tolls: bool = False
    ferry: bool = False
    highway: bool = False


class PlaceIn(BaseModel):
    name: str
    address: str = ""
    notes: str = ""
    lng: float | None = None
    lat: float | None = None


class OrderIn(BaseModel):
    name: str
    pickup_name: str = ""
    pickup_lng: float | None = None
    pickup_lat: float | None = None
    dropoff_name: str = ""
    dropoff_lng: float | None = None
    dropoff_lat: float | None = None
    mode: str = Field(default="exclusive", pattern="^(exclusive|shared)$")
    revenue: float = 0.0
    toll_option: str = Field(default="driver_all", pattern="^(driver_all|share_50|passenger_pays)$")
    deadline: str | None = None
    notes: str = ""


class RouteIn(BaseModel):
    origin: PointIn
    dest: PointIn
    waypoints: list[PointIn] = []
    policy: str = "time"
    depart_at: str | None = None
    avoid: AvoidOptionsIn = Field(default_factory=AvoidOptionsIn)
    provider: str | None = None
    force: bool = False


class FocusPointIn(BaseModel):
    """重点地点：额外单独取值，并对周边网格做局部校正。"""
    name: str = ""
    lng: float
    lat: float


class AnalysisJobIn(BaseModel):
    origin: PointIn
    origin_place_id: int | None = None
    label: str = ""
    policy: str = "time"
    depart_at: str | None = None
    radii_km: list[float] | None = None
    time_levels: list[float] | None = None
    distance_levels: list[float] | None = None
    cost_levels: list[float] | None = None
    focus_points: list[FocusPointIn] | None = None
    provider: str | None = None
    force: bool = False


class RecontourIn(BaseModel):
    time_levels: list[float] | None = None
    distance_levels: list[float] | None = None
    cost_levels: list[float] | None = None


class CompareJobIn(BaseModel):
    origin: PointIn
    dest: PointIn
    depart_at: str | None = None
    order_ids: list[int] = []
    priority: str = Field(default="net", pattern="^(net|extra_time|extra_distance)$")
    # 自己行程各段策略：原计划直达 / 去接乘客 / 送完乘客
    baseline_policy: Literal["time", "distance", "cost"] = "cost"
    pickup_leg_policy: Literal["time", "distance", "cost"] = "cost"
    final_leg_policy: Literal["time", "distance", "cost"] = "cost"
    # 载客段策略覆盖：{order_id: auto|time|distance|cost}，auto 按高速费承担方式决定
    order_policies: dict[str, Literal["auto", "time", "distance", "cost"]] = Field(default_factory=dict)
    avoid: AvoidOptionsIn = Field(default_factory=AvoidOptionsIn)
    provider: str | None = None


class InsertJobIn(BaseModel):
    origin: PointIn
    dest: PointIn
    depart_at: str | None = None
    waypoints: list[PointIn] = []
    policy: str = Field(default="time", pattern="^(time|distance|cost)$")
    # 可选：按路段覆盖策略，长度 = 插入点数 + 1；缺省时所有路段使用 policy
    segment_policies: list[Literal["time", "distance", "cost"]] | None = None
    avoid: AvoidOptionsIn = Field(default_factory=AvoidOptionsIn)
    provider: str | None = None


class InsertContourJobIn(BaseModel):
    """插入点代价等值线：在起终点走廊采样候选插入点，评估插入代价。"""

    origin: PointIn
    dest: PointIn
    depart_at: str | None = None
    policy: Literal["time", "distance", "cost"] = "time"
    resolution: Literal["coarse", "medium", "fine"] = "medium"
    corridor_ratio: float | None = None
    margin_ratio: float | None = None
    avoid: AvoidOptionsIn = Field(default_factory=AvoidOptionsIn)
    provider: str | None = None
    force: bool = False


class ProviderTestIn(BaseModel):
    provider: str


class ConfigPatchIn(BaseModel):
    providers: dict | None = None
    defaults: dict | None = None


class SettingsPatchIn(BaseModel):
    settings: dict


class ImportIn(BaseModel):
    data: dict
    mode: str = Field(default="merge", pattern="^(merge|replace)$")


class RegisterIn(BaseModel):
    username: str
    password: str
    invite_code: str | None = None


class LoginIn(BaseModel):
    username: str
    password: str


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str


class AuthSettingsIn(BaseModel):
    mode: Literal["open", "invite", "closed"]


class InviteGenIn(BaseModel):
    count: int = 1
