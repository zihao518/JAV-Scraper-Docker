"""
curl_cffi 兼容层：优先使用 TLS 指纹伪装（防 Cloudflare 403），
在缺少 curl_cffi wheel 的架构（如部分 arm64 环境）上自动降级到标准 requests，
避免整个服务因单个可选依赖无法安装而启动失败。
"""
from __future__ import annotations

try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:  # pragma: no cover - 仅无 wheel 的平台触发
    import requests as cffi_requests
    HAS_CURL_CFFI = False


def make_session(impersonate: str = None, **kwargs):
    if HAS_CURL_CFFI:
        return cffi_requests.Session(impersonate=impersonate, **kwargs)
    return cffi_requests.Session(**kwargs)


def get(url: str, **kwargs):
    if not HAS_CURL_CFFI:
        kwargs.pop("impersonate", None)
    return cffi_requests.get(url, **kwargs)
