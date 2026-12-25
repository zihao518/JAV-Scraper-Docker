"""
JAV SCRAPER Web 服务入口（无 Qt、无桌面依赖）。

容器默认挂载：
  /config  — 设置、Cookie、任务备份、日志、鉴权信息
  /media   — 只读源影片目录
  /output  — 整理落盘目标目录
本地直接运行时若上述目录不存在，自动回退到项目下的 .webdata/.webmedia/.weboutput。
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import queue
import threading
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

# 必须在 import config / core 之前确定路径环境变量
if not os.environ.get("JAV_SCRAPER_DATA_DIR"):
    os.environ["JAV_SCRAPER_DATA_DIR"] = "/config" if os.path.isdir("/config") else str(BASE_DIR / ".webdata")
if not os.environ.get("JAV_SCRAPER_OUTPUT_DIR"):
    os.environ["JAV_SCRAPER_OUTPUT_DIR"] = "/output" if os.path.isdir("/output") else str(BASE_DIR / ".weboutput")
if not os.environ.get("JAV_SCRAPER_MEDIA_DIR"):
    os.environ["JAV_SCRAPER_MEDIA_DIR"] = "/media" if os.path.isdir("/media") else str(BASE_DIR / ".webmedia")

for _d in (os.environ["JAV_SCRAPER_DATA_DIR"], os.environ["JAV_SCRAPER_OUTPUT_DIR"],
           os.environ["JAV_SCRAPER_MEDIA_DIR"]):
    Path(_d).mkdir(parents=True, exist_ok=True)

import requests
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.middleware.dispatcher import DispatcherMiddleware

from core import auth as auth_mod
from core import settings
from core.proxy import ProxyConfig, install_global_proxy, parse_proxy_input, test_proxy
from core.tasks import TaskManager, VIDEO_EXTENSIONS
from lib.logger import get_logger

log = get_logger(__name__)

settings.load()
auth = auth_mod.AuthManager()
tm = TaskManager()
install_global_proxy()

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["JSON_AS_ASCII"] = False


def _require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        token = request.cookies.get(auth_mod.COOKIE_NAME) or request.headers.get("X-Auth-Token", "")
        if not auth.verify_token(token):
            return jsonify({"error": "未登录", "auth_required": True}), 401
        return fn(*args, **kwargs)
    return wrapper


@app.before_request
def _guard_api():
    if request.path.startswith("/api/") and request.path not in ("/api/login", "/api/auth/status"):
        token = request.cookies.get(auth_mod.COOKIE_NAME) or request.headers.get("X-Auth-Token", "")
        if not auth.verify_token(token):
            return jsonify({"error": "未登录", "auth_required": True}), 401


@app.after_request
def _no_store(resp):
    # API 与前端静态资源都不缓存：否则浏览器拿旧 app.js，
    # 重新部署后界面行为和旧版一样（浏览按钮无反应即因此）
    if request.path.startswith("/api/") or request.path == "/" or request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# ==================== 鉴权 ====================

@app.route("/api/auth/status")
def auth_status():
    token = request.cookies.get(auth_mod.COOKIE_NAME) or request.headers.get("X-Auth-Token", "")
    return jsonify({"authenticated": auth.verify_token(token), "env_managed": auth.env_managed})


@app.route("/api/login", methods=["POST"])
def login():
    ip = request.remote_addr or "unknown"
    if auth.is_locked(ip):
        return jsonify({"error": "失败次数过多，请稍后再试"}), 429
    password = (request.get_json(silent=True) or {}).get("password", "")
    if auth.verify_password(password):
        auth.reset_failure(ip)
        resp = jsonify({"ok": True})
        resp.set_cookie(auth_mod.COOKIE_NAME, auth.make_token(), httponly=True,
                        samesite="Lax", max_age=auth_mod.SESSION_TTL, path="/")
        return resp
    auth.record_failure(ip)
    return jsonify({"error": "密码错误"}), 401


@app.route("/api/logout", methods=["POST"])
def logout():
    resp = jsonify({"ok": True})
    resp.delete_cookie(auth_mod.COOKIE_NAME, path="/")
    return resp


@app.route("/api/password", methods=["POST"])
def change_password():
    data = request.get_json(silent=True) or {}
    ok, msg = auth.change_password(data.get("old_password", ""), data.get("new_password", ""))
    if not ok:
        return jsonify({"error": msg}), 400
    resp = jsonify({"ok": True, "message": msg})
    resp.set_cookie(auth_mod.COOKIE_NAME, auth.make_token(), httponly=True,
                    samesite="Lax", max_age=auth_mod.SESSION_TTL, path="/")
    return resp


# ==================== 状态与实时事件 ====================

@app.route("/api/state")
def state():
    return jsonify(tm.snapshot())


@app.route("/api/events")
def events():
    q: queue.Queue = queue.Queue(maxsize=100)

    def on_event(event, payload):
        try:
            q.put_nowait((event, payload))
        except queue.Full:
            pass

    unsub = tm.subscribe(on_event)

    def stream():
        try:
            yield f"event: snapshot\ndata: {json.dumps(tm.snapshot(), ensure_ascii=False)}\n\n"
            while True:
                try:
                    event, payload = q.get(timeout=15)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                data = json.dumps({"snapshot": tm.snapshot(), "payload": payload}, ensure_ascii=False)
                yield f"event: {event}\ndata: {data}\n\n"
        finally:
            unsub()

    return Response(stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ==================== 目录浏览与导入 ====================

@app.route("/api/browse")
def browse():
    root_name = request.args.get("root", "media")
    rel = request.args.get("path", "")
    root = settings.MEDIA_ROOT if root_name == "media" else settings.OUTPUT_ROOT
    try:
        cur = settings.safe_join(root, rel)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not cur.is_dir():
        return jsonify({"error": "目录不存在"}), 404
    dirs, files = [], []
    try:
        for entry in sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if entry.name.startswith("."):
                continue
            item_rel = settings.display_rel(entry, root)
            if entry.is_dir():
                dirs.append({"path": item_rel, "name": entry.name})
            elif entry.name.lower().endswith(VIDEO_EXTENSIONS):
                files.append({"path": item_rel, "name": entry.name, "size": entry.stat().st_size})
    except PermissionError:
        return jsonify({"error": "无权限读取该目录，请检查 Docker 挂载权限"}), 403
    return jsonify({"root": root_name, "root_path": str(root), "path": settings.display_rel(cur, root),
                    "parent": settings.display_rel(cur.parent, root) if cur != root else None,
                    "dirs": dirs, "files": files})


@app.route("/api/import", methods=["POST"])
def import_paths():
    data = request.get_json(silent=True) or {}
    paths = data.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return jsonify({"error": "请选择要导入的文件或目录"}), 400
    try:
        result = tm.import_paths([str(p) for p in paths])
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, **result})


@app.route("/api/virtual", methods=["POST"])
def add_virtual():
    code = (request.get_json(silent=True) or {}).get("code", "")
    try:
        tid = tm.add_virtual_code(code)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "id": tid})


@app.route("/api/task/<path:task_id>", methods=["PATCH", "DELETE"])
def task_ops(task_id):
    if request.method == "DELETE":
        tm.remove_task(task_id)
        return jsonify({"ok": True})
    code = (request.get_json(silent=True) or {}).get("code", "")
    try:
        tm.update_code(task_id, code)
    except (KeyError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/scrape", methods=["POST"])
def scrape_all():
    force = bool((request.get_json(silent=True) or {}).get("force", False))
    return jsonify({"ok": True, "queued": tm.scrape_all(force=force)})


@app.route("/api/organize", methods=["POST"])
def organize_all():
    data = request.get_json(silent=True) or {}
    resolution = data.get("conflict_resolution")
    if resolution and resolution not in settings.CONFLICT_CHOICES:
        return jsonify({"error": "冲突策略非法"}), 400
    return jsonify({"ok": True, "queued": tm.organize_all(resolution)})


@app.route("/api/retry", methods=["POST"])
def retry_failed():
    return jsonify({"ok": True, "queued": tm.retry_failed()})


@app.route("/api/clear", methods=["POST"])
def clear_tasks():
    tm.clear_tasks()
    return jsonify({"ok": True})


@app.route("/api/undo", methods=["POST"])
def undo_organize():
    code = (request.get_json(silent=True) or {}).get("code", "")
    ok, msg = tm.undo_organize(code)
    return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)


@app.route("/api/cleanup/candidates")
def cleanup_candidates():
    return jsonify({"dirs": tm.cleanup_candidates()})


@app.route("/api/cleanup", methods=["POST"])
def cleanup():
    dirs = (request.get_json(silent=True) or {}).get("dirs") or []
    return jsonify({"ok": True, "removed": tm.cleanup_empty_dirs([str(d) for d in dirs])})


# ==================== 设置 / Cookie / 代理 ====================

@app.route("/api/settings", methods=["GET", "PUT"])
def settings_api():
    if request.method == "GET":
        return jsonify(settings.get())
    patch = request.get_json(silent=True) or {}
    try:
        updated = settings.update(patch)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    _sync_player_proxy()
    return jsonify({"ok": True, "settings": updated})


@app.route("/api/cookie", methods=["GET", "PUT"])
def cookie_api():
    if request.method == "GET":
        return jsonify({"cookie": settings.get_cookie_string()})
    data = request.get_json(silent=True) or {}
    settings.save_cookie_string(str(data.get("cookie", "")))
    return jsonify({"ok": True})


@app.route("/api/proxy/test", methods=["POST"])
def proxy_test():
    data = request.get_json(silent=True) or {}
    proxy = data.get("proxy")
    try:
        if isinstance(proxy, dict):
            cfg = ProxyConfig.from_dict(proxy)
        else:
            cfg = ProxyConfig.from_dict({"enabled": True, **parse_proxy_input(str(proxy or ""))})
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    ok, msg = test_proxy(cfg)
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/image")
def image_proxy():
    """后端代取海报/剧照：容器内浏览器或代理网络下也能显示预览图。"""
    url = request.args.get("url", "")
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("非法图片地址")
        try:
            ip = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            ip = None  # 域名不是 IP 字面量，跳过内网检查
        if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local):
            raise ValueError("不允许访问内网地址")
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    import hashlib
    cache_dir = os.path.join(os.environ.get("JAV_SCRAPER_CONFIG_DIR", "/config"), "image_cache")
    cache_file = os.path.join(cache_dir, hashlib.md5(url.encode()).hexdigest() + ".jpg")
    if os.path.isfile(cache_file):
        with open(cache_file, "rb") as f:
            return Response(f.read(), mimetype="image/jpeg",
                            headers={"Cache-Control": "public, max-age=86400"})
    try:
        from core.proxy import get_runtime_proxies
        r = requests.get(url, timeout=10, proxies=get_runtime_proxies(),
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return jsonify({"error": f"图片获取失败: HTTP {r.status_code}"}), 502
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(cache_file, "wb") as f:
                f.write(r.content)
            # 缓存上限 200 个，超了删最旧的
            files = sorted((os.path.join(cache_dir, x) for x in os.listdir(cache_dir)),
                           key=lambda p: os.path.getmtime(p))
            for old in files[:-200]:
                os.remove(old)
        except OSError:
            pass
        return Response(r.content, mimetype=r.headers.get("Content-Type", "image/jpeg"),
                        headers={"Cache-Control": "public, max-age=86400"})
    except Exception as e:
        return jsonify({"error": f"图片获取失败: {e}"}), 502


# ==================== 在线试看（鉴权 + 代理同步） ====================

_player_module = None


def _load_player():
    global _player_module
    if _player_module is None:
        spec = importlib.util.spec_from_file_location("av_player_server", BASE_DIR / "player" / "av_player_server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        @mod.app.before_request
        def _player_guard():
            token = request.cookies.get(auth_mod.COOKIE_NAME) or request.headers.get("X-Auth-Token", "")
            if not auth.verify_token(token):
                return "未登录", 401

        _player_module = mod
    return _player_module


def _sync_player_proxy():
    from core.proxy import get_runtime
    mod = _load_player()
    mod.PROXY = get_runtime().url or None


app.wsgi_app = DispatcherMiddleware(app.wsgi_app, {"/player": _load_player().app})
_sync_player_proxy()


if __name__ == "__main__":
    port = int(os.environ.get("WEB_PORT", "8080"))
    log.info("JAV SCRAPER Web 服务启动: http://0.0.0.0:%d", port)
    from waitress import serve
    serve(app, host="0.0.0.0", port=port, threads=8)
