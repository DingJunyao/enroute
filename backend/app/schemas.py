"""请求体 Pydantic 模型。"""
from pydantic import BaseModel, Field


class PointIn(BaseModel):
    name: str = ""
    lng: float | None = None
    lat: float | None = None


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
    provider: str | None = None
    force: bool = False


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
    provider: str | None = None


class InsertJobIn(BaseModel):
    origin: PointIn
    dest: PointIn
    depart_at: str | None = None
    waypoints: list[PointIn] = []
    provider: str | None = None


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
