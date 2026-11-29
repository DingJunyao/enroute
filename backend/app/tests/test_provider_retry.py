"""服务商限流重试：CUQPS/QPS/并发超限指数退避重试，其他错误立即抛出。"""
import asyncio

import pytest

from app.services.providers.amap import AmapProvider
from app.services.providers.base import ProviderError

AMAP_REPLY = {
    "status": "1",
    "route": {"paths": [{"distance": "1000", "cost": {"duration": "100", "tolls": "0", "toll_distance": "0"}, "steps": []}]},
}


def _provider() -> AmapProvider:
    p = AmapProvider({"ws_key": "k"})
    p._limiter = None  # 本地限速器不参与单测（不引入真实 sleep）
    return p


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    async def _instant(_delay):
        return None

    monkeypatch.setattr(asyncio, "sleep", _instant)


def test_cuqps_concurrency_error_retries_then_succeeds(monkeypatch):
    # 10020 并发超限与 10021 同文案，都必须重试
    p = _provider()
    calls = {"n": 0}

    async def fake(url, params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderError("amap", "CUQPS_HAS_EXCEEDED_THE_LIMIT (infocode=10020)")
        return AMAP_REPLY

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0)))
    assert out["distance_m"] == 1000
    assert calls["n"] == 2


def test_qps_error_10021_retries_then_succeeds(monkeypatch):
    p = _provider()
    calls = {"n": 0}

    async def fake(url, params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderError("amap", "CUQPS_HAS_EXCEEDED_THE_LIMIT (infocode=10021)")
        return AMAP_REPLY

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0)))
    assert calls["n"] == 2
    assert out["duration_s"] == 100


def test_non_rate_limit_error_raises_immediately(monkeypatch):
    p = _provider()
    calls = {"n": 0}

    async def fake(url, params):
        calls["n"] += 1
        raise ProviderError("amap", "INVALID_USER_KEY (infocode=10001)")

    monkeypatch.setattr(p, "_get_json", fake)
    with pytest.raises(ProviderError):
        asyncio.run(p.route((116.4, 39.9), (116.5, 40.0)))
    assert calls["n"] == 1


def test_persistent_rate_limit_gives_up_after_attempts(monkeypatch):
    p = _provider()
    calls = {"n": 0}

    async def fake(url, params):
        calls["n"] += 1
        raise ProviderError("amap", "CUQPS_HAS_EXCEEDED_THE_LIMIT (infocode=10019)")

    monkeypatch.setattr(p, "_get_json", fake)
    with pytest.raises(ProviderError):
        asyncio.run(p.route((116.4, 39.9), (116.5, 40.0)))
    assert calls["n"] == 3  # 默认 3 次尝试
