"""
统一出站代理管理（Web / Docker 与桌面端共用）。

设计要点：
- 用户只需在 Web 设置里打开代理开关，填写局域网代理的 IP 与端口（可选协议与鉴权）。
- 通过 install_global_proxy() 拦截 requests 与 curl_cffi 的 Session.request，
  让 JAVDB、JAV321 灾备、Cookie 自动登录、图片/剧照下载、在线试看提取与流代理
  全部统一走同一份代理配置，不留绕过缺口。
- strict=True（默认）时，即使调用方（如 JAV321 适配器）显式以 proxies=None
  尝试「直连降级」也会被强制转回代理，避免代理开关形同虚设、暴露真实出口 IP。
- 访问本机回环地址（127.0.0.1 / localhost）的请求永远直连，防止服务自身被绕道。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, asdict
from typing import Any, Dict, Optional
from urllib.parse import quote, urlparse

import requests

from lib.logger import get_logger

log = get_logger(__name__)

TEST_URLS = ("https://javdb.com", "https://www.google.com")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


@dataclass
class ProxyConfig:
    enabled: bool = False
    scheme: str = "http"        # http / socks5 / socks5h
    host: str = ""              # 局域网代理 IP 或域名
    port: int = 0
    username: str = ""
    password: str = ""
    strict: bool = True         # 开启代理后禁止直连降级

    @property
    def url(self) -> str:
        if not self.enabled or not self.host:
            return ""
        scheme = self.scheme if self.scheme in ("http", "https", "socks5", "socks5h") else "http"
        auth = ""
        if self.username:
            auth = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}@"
        port_part = f":{int(self.port)}" if self.port else ""
        return f"{scheme}://{auth}{self.host}{port_part}"

    def as_requests_proxies(self) -> Optional[Dict[str, str]]:
        url = self.url
        return {"http": url, "https": url} if url else None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["url"] = self.url
        return data

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ProxyConfig":
        if not isinstance(data, dict):
            return cls()
        # 兼容桌面端 settings_backup.json 中的 proxy_url 字段
        legacy_url = str(data.get("proxy_url") or "").strip()
        host, port, scheme, username, password = "", 0, "http", "", ""
        if legacy_url:
            parsed = urlparse(legacy_url if "://" in legacy_url else "http://" + legacy_url)
            scheme = parsed.scheme or "http"
            host = parsed.hostname or ""
            port = parsed.port or 0
            username = parsed.username or ""
            password = parsed.password or ""
        return cls(
            enabled=bool(data.get("enabled", data.get("custom_proxy", False))),
            scheme=str(data.get("scheme", scheme) or scheme),
            host=str(data.get("host", host) or host).strip(),
            port=int(data.get("port") or port or 0),
            username=str(data.get("username", username) or username),
            password=str(data.get("password", password) or password),
            strict=bool(data.get("strict", True)),
        )


def parse_proxy_input(raw: str, default_scheme: str = "http") -> Dict[str, Any]:
    """
    解析用户输入的代理地址。既接受 '192.168.1.10:7890'，
    也接受 'http://192.168.1.10:7890' 或 'socks5://user:pass@192.168.1.10:1080'。
    返回可直接构造 ProxyConfig 的字典；格式非法时抛 ValueError。
    """
    raw = (raw or "").strip()
    if not raw:
        return {"scheme": default_scheme, "host": "", "port": 0, "username": "", "password": ""}
    text = raw if "://" in raw else f"{default_scheme}://{raw}"
    parsed = urlparse(text)
    scheme = parsed.scheme or default_scheme
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError(f"不支持的代理协议: {scheme}（仅支持 http / socks5）")
    host = parsed.hostname or ""
    port = parsed.port or 0
    if not host:
        raise ValueError("代理地址缺少 IP 或主机名")
    if not (1 <= port <= 65535):
        raise ValueError("代理端口必须在 1–65535 之间")
    return {
        "scheme": scheme,
        "host": host,
        "port": port,
        "username": parsed.username or "",
        "password": parsed.password or "",
    }


_runtime = ProxyConfig()
_lock = threading.RLock()
_installed = False


def set_runtime(cfg: ProxyConfig) -> None:
    global _runtime
    with _lock:
        _runtime = cfg
    log.info("出站代理已更新: enabled=%s url=%s strict=%s", cfg.enabled, cfg.url or "(无)", cfg.strict)


def get_runtime() -> ProxyConfig:
    with _lock:
        return _runtime


def get_runtime_proxies() -> Optional[Dict[str, str]]:
    return get_runtime().as_requests_proxies()


def _is_loopback(url: Any) -> bool:
    try:
        return (urlparse(str(url)).hostname or "").lower() in LOOPBACK_HOSTS
    except Exception:
        return False


def install_global_proxy() -> None:
    """幂等地为 requests 与 curl_cffi 注入统一代理（仅 Web/容器入口调用）。"""
    global _installed
    with _lock:
        if _installed:
            return
        try:
            import curl_cffi.requests as cffi_requests
        except ImportError:
            cffi_requests = None  # 无 curl_cffi wheel 的架构只 patch 标准 requests

        def _patch(session_cls, is_cffi=False):
            original = session_cls.request
            if getattr(original, "_jav_proxy_patched", False):
                return

            def patched(self, method, url, *args, **kwargs):
                cfg = get_runtime()
                if cfg.enabled and cfg.url and not _is_loopback(url):
                    explicit = kwargs.get("proxies")
                    explicit_proxy = kwargs.get("proxy") if is_cffi else None
                    # 严格模式拦截直连降级（proxies=None）；非严格模式仅在未指定代理时注入
                    if not explicit_proxy and (explicit is None or explicit == {} or (cfg.strict and explicit is None)):
                        kwargs["proxies"] = cfg.as_requests_proxies()
                return original(self, method, url, *args, **kwargs)

            patched._jav_proxy_patched = True
            session_cls.request = patched

        _patch(requests.Session, is_cffi=False)
        if cffi_requests is not None:
            _patch(cffi_requests.Session, is_cffi=True)
        _installed = True
        log.info("统一出站代理拦截器已安装 (%s)",
                 "requests + curl_cffi" if cffi_requests is not None else "requests, curl_cffi 不可用已降级")


def test_proxy(cfg: ProxyConfig, timeout: float = 8.0) -> tuple[bool, str]:
    """在调用方线程中测试代理连通性，同时覆盖 requests 与 curl_cffi 两条刮削链路。"""
    if not cfg.enabled or not cfg.url:
        return False, "代理未开启或未填写 IP/端口"
    if cfg.host.lower() in LOOPBACK_HOSTS:
        return False, (
            "不能填 127.0.0.1 / localhost：在容器内它指向容器自身。"
            "请填宿主机局域网 IP（如 192.168.1.10），本地 Docker Desktop 可用 host.docker.internal"
        )
    proxies = cfg.as_requests_proxies()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    clients = [("requests", requests.get)]
    try:
        from curl_cffi import requests as cffi_requests
        clients.append(("curl_cffi", cffi_requests.get))
    except Exception:
        pass
    for name, getter in clients:
        last_err = ""
        for url in TEST_URLS:
            try:
                r = getter(url, timeout=timeout, proxies=proxies, headers=headers)
                if r.status_code in (200, 301, 302, 403):
                    break
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                last_err = str(e)[:160]
        else:
            return False, f"{name} 链路连接失败: {last_err or '代理不可用'}"
    return True, f"连接正常 (requests + curl_cffi 均通过 {cfg.host}:{cfg.port} 出网)"
