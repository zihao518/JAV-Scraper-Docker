"""Web / Docker 核心能力测试：代理、鉴权、路径安全、任务管理与 API。"""
import json
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="jav_scraper_web_test_"))
os.environ["JAV_SCRAPER_DATA_DIR"] = str(_TMP / "config")
os.environ["JAV_SCRAPER_OUTPUT_DIR"] = str(_TMP / "output")
os.environ["JAV_SCRAPER_MEDIA_DIR"] = str(_TMP / "media")
os.environ["WEB_PASSWORD"] = "test-secret-password"
for _p in (os.environ["JAV_SCRAPER_DATA_DIR"], os.environ["JAV_SCRAPER_OUTPUT_DIR"],
           os.environ["JAV_SCRAPER_MEDIA_DIR"]):
    Path(_p).mkdir(parents=True, exist_ok=True)

from core import auth as auth_mod
from core import settings
from core.proxy import ProxyConfig, install_global_proxy, parse_proxy_input, set_runtime
from core.tasks import TaskManager
from gui import task_status as TS
from web.app import app

import pytest


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """单元测试不发起真实外网刮削，且每个用例之间隔离任务与代理状态。"""
    def fake_pipeline(**kwargs):
        cb = kwargs.get("on_finish")
        if cb:
            cb(kwargs["file_path"], "scrape_success")
        return "scrape_success"
    monkeypatch.setattr("core.tasks.run_scrape_pipeline", fake_pipeline)
    settings._atomic_dump({}, settings.CONFIG_ROOT / "web_tasks.json")
    settings.update({"proxy": {"enabled": False}})
    yield
    settings._atomic_dump({}, settings.CONFIG_ROOT / "web_tasks.json")
    settings.update({"proxy": {"enabled": False}})


def test_proxy_url_and_parse():
    cfg = ProxyConfig(enabled=True, scheme="http", host="192.168.1.10", port=7890)
    assert cfg.url == "http://192.168.1.10:7890"
    assert cfg.as_requests_proxies() == {"http": cfg.url, "https": cfg.url}
    parsed = parse_proxy_input("socks5://u:p@192.168.1.20:1080")
    assert parsed["scheme"] == "socks5"
    assert parsed["host"] == "192.168.1.20" and parsed["port"] == 1080
    assert parsed["username"] == "u" and parsed["password"] == "p"
    assert ProxyConfig.from_dict({"custom_proxy": True, "proxy_url": "http://10.0.0.2:8080"}).url == "http://10.0.0.2:8080"


def test_proxy_global_injection_and_strict(monkeypatch):
    import requests
    install_global_proxy()
    calls = []
    import curl_cffi.requests as cffi_requests

    def fake_send(self, request, *args, **kwargs):
        calls.append((request.url, kwargs.get("proxies")))
        return "ok"

    monkeypatch.setattr(requests.Session, "send", fake_send)
    assert getattr(cffi_requests.Session.request, "_jav_proxy_patched", False)

    set_runtime(ProxyConfig(enabled=True, host="192.168.1.10", port=7890, strict=True))
    expected = {"http": "http://192.168.1.10:7890", "https": "http://192.168.1.10:7890"}

    def uses_proxy():
        p = calls[-1][1] or {}
        return p.get("http") == expected["http"] and p.get("https") == expected["https"]

    # 普通请求自动注入
    assert requests.get("https://javdb.com") == "ok"
    assert uses_proxy()
    # 严格模式拦截 JAV321 的直连降级（proxies=None）
    requests.get("https://www.jav321.com", proxies=None)
    assert uses_proxy()
    # 本机回环地址永远直连（requests 会以 no_proxy 形式保留回环直连规则）
    requests.get("http://127.0.0.1:8080/api/state")
    assert not (calls[-1][1] or {}).get("http")
    set_runtime(ProxyConfig())


def test_auth_flow_and_rate_limit():
    mgr = auth_mod.AuthManager(env_password="env-pass")
    assert mgr.verify_password("env-pass")
    assert not mgr.verify_password("wrong")
    token = mgr.make_token()
    assert mgr.verify_token(token)
    assert not mgr.verify_token(token + "tampered")
    for _ in range(5):
        mgr.record_failure("1.2.3.4")
    assert mgr.is_locked("1.2.3.4")
    ok, _ = mgr.change_password("env-pass", "another-pass")
    assert not ok  # 环境变量管理时禁止页面改密


def test_safe_join_blocks_traversal():
    assert settings.safe_join(settings.MEDIA_ROOT, "sub/a.mp4").name == "a.mp4"
    try:
        settings.safe_join(settings.MEDIA_ROOT, "../../etc/passwd")
        assert False, "应当拒绝路径穿越"
    except ValueError:
        pass


def test_web_api_auth_and_core_routes():
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/api/state").status_code == 401
    assert client.get("/player/").status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    r = client.post("/api/login", json={"password": "test-secret-password"})
    assert r.status_code == 200
    assert client.get("/api/state").status_code == 200
    assert client.get("/api/browse").status_code == 200
    assert client.get("/player/hls.min.js").status_code == 200
    assert client.get("/api/events").content_type.startswith("text/event-stream")
    r = client.post("/api/virtual", json={"code": "IPX-123"})
    assert r.status_code == 200 and r.json["ok"]
    state = client.get("/api/state").json
    assert any(t["code"] == "IPX-123" for t in state["tasks"])
    r = client.put("/api/settings", json={"proxy": {
        "enabled": True, "host": "192.168.1.10", "port": 7890, "strict": True}})
    assert r.status_code == 200
    assert r.json["settings"]["proxy"]["url"] == "http://192.168.1.10:7890"
    # 路径穿越导入被拒绝
    assert client.post("/api/import", json={"paths": ["../../etc/passwd"]}).status_code == 400
    settings.update({"proxy": {"enabled": False}})
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/state").status_code == 401


def test_task_manager_grouping_and_restart_recovery():
    mgr = TaskManager()
    media = settings.MEDIA_ROOT
    d = media / "batch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "IPX-123.mp4").write_bytes(b"x")
    (d / "IPX-123-CD2.mp4").write_bytes(b"x")
    (d / "no_code_here.mp4").write_bytes(b"x")
    result = mgr.import_paths(["batch"])
    assert result["added"] == 2
    state = mgr.snapshot()
    tasks = {t["code"]: t for t in state["tasks"]}
    assert tasks["IPX-123"]["extra_count"] == 1
    assert tasks[""]["status"] == TS.CODE_MISSING
    # 模拟重启恢复：把运行中任务写盘后重新加载
    mgr.tasks[tasks["IPX-123"]["id"]]["status"] = TS.SCRAPING
    settings._atomic_dump(mgr._serialize(), settings.CONFIG_ROOT / "web_tasks.json")
    restored = TaskManager()
    t = next(x for x in restored.snapshot()["tasks"] if x["code"] == "IPX-123")
    assert t["status"] == TS.WAITING and "重启" in t["progress_text"]
