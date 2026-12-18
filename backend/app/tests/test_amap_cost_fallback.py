"""高德成本优先兜底：strategy=1 仍带收费时补查 35（不走高速），划算才换。

离线测试：monkeypatch _get_json，按请求里的 strategy 分支返回不同路线。
"""
import asyncio

import pytest

from app.services.providers.amap import AmapProvider
from app.services.providers.base import ProviderError


def _reply(distance_m: int, tolls: int) -> dict:
    return {
        "status": "1",
        "route": {"paths": [{
            "distance": str(distance_m),
            "cost": {"duration": "100", "tolls": str(tolls), "toll_distance": "0"},
            "steps": [],
        }]},
    }


def _provider() -> AmapProvider:
    p = AmapProvider({"ws_key": "k"})
    p._limiter = None
    return p


def test_cost_policy_switches_to_free_route(monkeypatch):
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        return _reply(35000, 10) if params["strategy"] == 1 else _reply(38000, 0)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="cost"))
    assert seen == [1, 35]
    assert out["strategy"] == 35
    assert out["has_toll"] is False
    assert out["avoid"]["selected_is_primary"] is False
    assert out["avoid"]["satisfied"]["tolls"] is True
    assert out["avoid"]["primary"]["strategy"] == 1


def test_cost_policy_keeps_toll_route_if_free_detour_too_long(monkeypatch):
    # 免费路线 +15km，高速费 ¥10 按 1 元/km 只抵 10km，不划算则维持原方案
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        return _reply(35000, 10) if params["strategy"] == 1 else _reply(50000, 0)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="cost"))
    assert seen == [1, 35]
    assert out["strategy"] == 1
    assert out["has_toll"] is True


def test_cost_policy_keeps_primary_when_free_alt_also_tolls(monkeypatch):
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        return _reply(35000, 10) if params["strategy"] == 1 else _reply(36000, 8)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="cost"))
    assert seen == [1, 35]
    assert out["strategy"] == 1


def test_cost_policy_keeps_primary_when_free_alt_fails(monkeypatch):
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        if params["strategy"] == 35:
            raise ProviderError("amap", "INVALID_USER_KEY (infocode=10001)")
        return _reply(35000, 10)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="cost"))
    assert seen == [1, 35]
    assert out["strategy"] == 1


def test_toll_free_primary_skips_fallback(monkeypatch):
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        return _reply(35000, 0)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="cost"))
    assert seen == [1]
    assert out["strategy"] == 1


def test_time_policy_never_triggers_fallback(monkeypatch):
    p = _provider()
    seen = []

    async def fake(url, params):
        seen.append(params["strategy"])
        return _reply(35000, 10)

    monkeypatch.setattr(p, "_get_json", fake)
    out = asyncio.run(p.route((116.4, 39.9), (116.5, 40.0), policy="time"))
    assert seen == [32]
    assert out["strategy"] == 32
