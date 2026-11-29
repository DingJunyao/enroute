"""服务商适配层基类。

统一约定：
- 所有坐标进出均为 GCJ02（百度用 coord_type/ret_coordtype 参数保证）；
- route() 返回「静态/平峰」耗时（秒），不在这里做时段缩放——
  缩放统一由路由服务层按出发时间处理，缓存才能跨时段复用；
- realtime=True 表示使用服务商实时路况（仅支持的服务商）。
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass

import httpx

LngLat = tuple[float, float]


class ProviderError(RuntimeError):
    def __init__(self, provider: str, message: str):
        self.provider = provider
        super().__init__(f"[{provider}] {message}")


class RateLimiter:
    """按 QPS 匀速放行请求（个人开发者 key 普遍限流 3~5 QPS）。"""

    def __init__(self, qps: float):
        self.interval = 1.0 / qps if qps > 0 else 0.0
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        if self.interval <= 0:
            return
        async with self._lock:
            import time as _time

            now = _time.monotonic()
            wait = self._last + self.interval - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = _time.monotonic()
            self._last = now


@dataclass
class Capabilities:
    realtime_traffic: bool = False  # 支持实时路况
    toll_amount: bool = False       # 直接返回高速费金额（元）
    toll_distance: bool = False     # 返回收费里程（米）
    geocode: bool = False           # 地理编码
    poi_search: bool = False        # POI 搜索


class BaseProvider:
    id = "base"
    label = "未命名"
    description = ""
    required_fields: list[str] = []   # Web 服务凭据字段（缺失则 not ready）
    jsapi_fields: list[str] = []      # 前端显示引擎凭据字段
    capabilities = Capabilities()
    concurrency = 4
    qps = 0  # 0 = 不限速
    request_timeout = 15.0
    supports_avoid = False  # 是否支持避开收费/轮渡/高速的条件选路
    # 限流报错特征（infocode / 文本片段，小写匹配）：
    # 高德 CUQPS/QPS_HAS_EXCEEDED_THE_LIMIT 对应 10011/10019/10020/10021；
    # 百度/腾讯的超限文案含「并发」/「QPS」。
    rate_limit_markers: tuple[str, ...] = ("10011", "10019", "10020", "10021", "cuqps", "qps", "并发")

    def __init__(self, creds: dict | None = None):
        self.creds = dict(creds or {})
        self._client: httpx.AsyncClient | None = None
        self._limiter = RateLimiter(self.qps) if self.qps > 0 else None

    @property
    def ready(self) -> bool:
        return all(bool(self.creds.get(f)) for f in self.required_fields)

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.request_timeout)
        return self._client

    async def aclose(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def _get_json(self, url: str, params: dict) -> dict:
        if self._limiter:
            await self._limiter.acquire()
        client = await self._http()
        try:
            resp = await client.get(url, params={k: v for k, v in params.items() if v is not None})
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(self.id, f"网络请求失败: {exc}") from exc

    def _is_rate_limit(self, exc: ProviderError) -> bool:
        text = str(exc).lower()
        return any(marker in text for marker in self.rate_limit_markers)

    async def _get_json_retry(self, url: str, params: dict, attempts: int = 3) -> dict:
        """限流（QPS/并发超限，如 CUQPS_HAS_EXCEEDED_THE_LIMIT）时指数退避重试。

        服务商侧的限流窗口与本地限速器难以逐一对齐，突发对比请求时可能
        偶发命中；重试会再次经过本地限速器排队，通常第二次即成功。
        """
        for i in range(attempts):
            try:
                return await self._get_json(url, params)
            except ProviderError as exc:
                if not self._is_rate_limit(exc) or i == attempts - 1:
                    raise
                await asyncio.sleep(0.8 * 2 ** i)

    # ---- 统一接口 ----

    async def route(
        self,
        origin: LngLat,
        dest: LngLat,
        *,
        waypoints: list[LngLat] | None = None,
        policy: str = "time",
        realtime: bool = False,
        include_traffic: bool = False,
        avoid_tolls: bool = False,
        avoid_ferry: bool = False,
        avoid_highway: bool = False,
        limiter: asyncio.Semaphore | None = None,
    ) -> dict:
        """驾车路线。返回 {distance_m, duration_s(静态), toll_yuan?, toll_distance_m?, path[[lng,lat]...]}

        include_traffic=True 表示「现在出发」，即使耗时不用实时策略，也请服务商
        附带当前路况段（用于路线着色）；是否返回由服务商能力决定。
        """
        raise NotImplementedError

    async def geocode(self, query: str, city: str | None = None) -> list[dict]:
        """地址 → 坐标。返回 [{name, address, lng, lat}]（GCJ02）。"""
        return []

    async def reverse_geocode(self, lng: float, lat: float) -> dict | None:
        """坐标 → 地址描述。"""
        return None

    async def poi_search(self, query: str, city: str | None = None, near: LngLat | None = None, radius: int = 5000) -> list[dict]:
        """POI 搜索。返回 [{name, address, lng, lat}]（GCJ02）。"""
        return []

    def meta(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "capabilities": asdict(self.capabilities),
            "ready": self.ready,
            "concurrency": self.concurrency,
            "required_fields": self.required_fields,
            "jsapi_fields": self.jsapi_fields,
        }
