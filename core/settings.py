"""
Web 设置与 Cookie 持久化（独立于桌面端 settings_backup.json，避免两套路径语义混用）。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import config
from core.proxy import ProxyConfig, install_global_proxy, set_runtime
from gui import task_status as TS
from lib.logger import get_logger

log = get_logger(__name__)

MEDIA_ROOT = Path(os.environ.get("JAV_SCRAPER_MEDIA_DIR", "/media")).resolve()
OUTPUT_ROOT = Path(os.environ.get("JAV_SCRAPER_OUTPUT_DIR", "/output")).resolve()
CONFIG_ROOT = Path(os.environ.get("JAV_SCRAPER_DATA_DIR", str(config.DATA_DIR))).resolve()

SETTINGS_FILE = CONFIG_ROOT / "web_settings.json"
CONFLICT_CHOICES = ("skip", "only_meta", "keep_both", "overwrite")

DEFAULTS: Dict[str, Any] = {
    "output_dir": str(OUTPUT_ROOT),
    "rename_template": "{actor}/{[code]} {title}",
    "download_samples": True,
    "write_subtitle_tag": True,
    "conflict_resolution": "keep_both",
    "scrape_concurrency": 3,
    "rate_limit_interval": 1.0,
    "proxy": ProxyConfig().to_dict(),
}

_lock = threading.RLock()
_current: Dict[str, Any] = dict(DEFAULTS)


_dump_lock = threading.Lock()


def _atomic_dump(obj: Any, filepath: Path) -> None:
    with _dump_lock:
        filepath.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(filepath) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if filepath.exists():
            try:
                os.replace(filepath, str(filepath) + ".bak")
            except FileNotFoundError:
                pass
        os.replace(tmp, filepath)


def safe_join(root: Path, rel: str) -> Path:
    """将 Web 端相对路径安全解析到挂载根之内，阻止路径穿越。"""
    root = Path(root).resolve()
    rel = (rel or "").strip().lstrip("/\\")
    target = (root / rel).resolve() if rel else root
    if target != root and root not in target.parents:
        raise ValueError("路径超出允许的挂载目录")
    return target


def display_rel(path: str | Path, root: Path) -> str:
    p = Path(path).resolve()
    r = Path(root).resolve()
    try:
        return p.relative_to(r).as_posix() or "."
    except ValueError:
        return p.as_posix()


def apply_runtime(settings: Dict[str, Any]) -> None:
    """把设置应用到运行时：代理、并发池、全局限速器、在线试看代理。"""
    cfg = ProxyConfig.from_dict(settings.get("proxy"))
    set_runtime(cfg)
    install_global_proxy()

    try:
        interval = max(0.1, float(settings.get("rate_limit_interval", 1.0)))
        config.JAVDB["rate_limit_interval"] = interval
        from lib.rate_limiter import get_limiter
        get_limiter("javdb", interval).min_interval = interval
    except Exception as e:
        log.warning("应用限速设置失败: %s", e)

    try:
        import sys
        player_mod = sys.modules.get("av_player_server")
        if player_mod is not None:
            player_mod.PROXY = cfg.url or None
        from gui.player_service import _state as player_state
        if player_state.get("module") is not None:
            player_state["module"].PROXY = cfg.url or None
    except Exception:
        pass


def load() -> Dict[str, Any]:
    global _current
    with _lock:
        data = dict(DEFAULTS)
        if SETTINGS_FILE.exists():
            try:
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
            except Exception as e:
                log.error("读取 Web 设置失败: %s", e)
        data["proxy"] = ProxyConfig.from_dict(data.get("proxy")).to_dict()
        # 容器内输出目录始终约束在 OUTPUT_ROOT 内
        out = str(data.get("output_dir") or OUTPUT_ROOT)
        try:
            safe_join(OUTPUT_ROOT, display_rel(out, OUTPUT_ROOT))
        except ValueError:
            out = str(OUTPUT_ROOT)
        data["output_dir"] = str(safe_join(OUTPUT_ROOT, display_rel(out, OUTPUT_ROOT)))
        _current = data
        apply_runtime(_current)
        return dict(_current)


def get() -> Dict[str, Any]:
    with _lock:
        return dict(_current)


def update(patch: Dict[str, Any]) -> Dict[str, Any]:
    global _current
    with _lock:
        data = dict(_current)
        allowed = set(DEFAULTS) - {"proxy"}
        for k, v in patch.items():
            if k in allowed:
                data[k] = v
            elif k == "proxy" and isinstance(v, dict):
                data["proxy"] = ProxyConfig.from_dict(v).to_dict()
        if data["conflict_resolution"] not in CONFLICT_CHOICES:
            data["conflict_resolution"] = "keep_both"
        data["scrape_concurrency"] = max(1, min(8, int(data.get("scrape_concurrency", 3) or 3)))
        data["rate_limit_interval"] = max(0.1, min(60.0, float(data.get("rate_limit_interval", 1.0) or 1.0)))
        # 输出目录只允许在 /output 挂载点内
        out = str(data.get("output_dir") or OUTPUT_ROOT)
        try:
            data["output_dir"] = str(safe_join(OUTPUT_ROOT, display_rel(out, OUTPUT_ROOT)))
        except ValueError as e:
            raise ValueError(str(e))
        _atomic_dump(data, SETTINGS_FILE)
        _current = data
        apply_runtime(_current)
        return dict(_current)


def get_cookie_string() -> str:
    path = Path(config.COOKIE_FILE)
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return "; ".join(f"{k}={v}" for k, v in data.items())
    except Exception as e:
        log.error("读取 Cookie 失败: %s", e)
    return ""


def save_cookie_string(cookie_str: str) -> None:
    cookies_dict: Dict[str, str] = {}
    for item in (cookie_str or "").split(";"):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
            if k.strip():
                cookies_dict[k.strip()] = v.strip()
    path = Path(config.COOKIE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_dump(cookies_dict, path)
