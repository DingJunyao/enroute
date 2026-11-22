"""Provider 注册与选择。auto 链：高德 → 百度 → 腾讯 → 演示模式。"""
from __future__ import annotations

from .amap import AmapProvider
from .base import BaseProvider, ProviderError
from .baidu import BaiduProvider
from .mock import MockProvider
from .tencent import TencentProvider

PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    c.id: c for c in (AmapProvider, BaiduProvider, TencentProvider, MockProvider)
}
AUTO_CHAIN = ["amap", "baidu", "tencent"]


def create(provider_id: str, providers_cfg: dict | None) -> BaseProvider:
    cls = PROVIDER_CLASSES.get(provider_id)
    if cls is None:
        raise ProviderError(provider_id, f"未知服务商 {provider_id}")
    return cls(((providers_cfg or {}).get(provider_id) or {}))


def resolve(requested: str | None, providers_cfg: dict | None) -> BaseProvider:
    """按请求或 auto 链解析可用 provider；全未配置则演示模式。"""
    if requested and requested != "auto":
        p = create(requested, providers_cfg)
        if not p.ready:
            raise ProviderError(p.id, f"未配置 {p.label} 的 Web 服务凭据，请到设置页填写")
        return p
    for pid in AUTO_CHAIN:
        p = create(pid, providers_cfg)
        if p.ready:
            return p
    return create("mock", providers_cfg)


def list_all(providers_cfg: dict | None) -> list[dict]:
    return [create(pid, providers_cfg).meta() for pid in ("amap", "baidu", "tencent", "mock")]
