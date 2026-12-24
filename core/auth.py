"""
Web 单密码鉴权：环境变量预设 / 首次随机生成 + 签名 HttpOnly 会话 Cookie + 失败限流。
覆盖所有 REST API、SSE 进度流以及在线试看播放器路由。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import config
from lib.logger import get_logger

log = get_logger(__name__)

COOKIE_NAME = "jav_scraper_session"
SESSION_TTL = 7 * 24 * 3600
MAX_FAILS = 5
LOCK_SECONDS = 60
AUTH_FILE = Path(os.environ.get("JAV_SCRAPER_DATA_DIR", str(config.DATA_DIR))) / "web_auth.json"


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()


class AuthManager:
    def __init__(self, env_password: Optional[str] = None):
        self._lock = threading.RLock()
        self._data: Dict = {}
        self._fails: Dict[str, Dict[str, float]] = {}
        if AUTH_FILE.exists():
            try:
                self._data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
            except Exception as e:
                log.error("读取鉴权配置失败: %s", e)
        if not self._data.get("secret"):
            self._data["secret"] = secrets.token_hex(32)
        env_pw = env_password if env_password is not None else os.environ.get("WEB_PASSWORD", "")
        env_pw = env_pw.strip()
        if env_pw:
            self._data["env_managed"] = True
            self._data["salt"] = secrets.token_hex(16)
            self._data["hash"] = _hash_password(env_pw, self._data["salt"])
            self._save()
        elif self._data.get("hash") and not self._data.get("env_managed"):
            # 已有随机密码（/config/web_auth.json 已存在）：不重复生成，
            # 否则每次重启密码都变。忘记密码时删除该文件后重启即可重新生成。
            print("Web 登录密码已在首次启动时生成（保存在 /config/web_auth.json 的哈希中，"
                  "日志不再重复输出）。忘记密码：删除 /config/web_auth.json 后重启容器，"
                  "新随机密码会打印在日志中；或在 docker-compose.yml 设置 WEB_PASSWORD 后重启。", flush=True)
        elif not self._data.get("hash") or self._data.get("env_managed"):
            # 未设置 WEB_PASSWORD（含从 compose 中移除的情况）：生成随机密码打印到容器日志
            generated = secrets.token_urlsafe(12)
            self._data["env_managed"] = False
            self._data["salt"] = secrets.token_hex(16)
            self._data["hash"] = _hash_password(generated, self._data["salt"])
            self._save()
            banner = (
                "=" * 68 + "\n"
                f"Web 登录密码为  {generated}\n"
                "请妥善保存，登录后在「设置 → 安全」中修改；或在 docker-compose.yml 的 WEB_PASSWORD 中指定\n"
                + "=" * 68
            )
            # 同时写 stdout 并 flush：部分 NAS 日志界面只采集 stdout，
            # 只走 logging(stderr) 时随机密码可能看不到。
            print(banner, flush=True)
            log.warning("Web 登录密码为  %s", generated)

    def _save(self) -> None:
        AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(AUTH_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, AUTH_FILE)

    @property
    def env_managed(self) -> bool:
        return bool(self._data.get("env_managed"))

    def is_locked(self, ip: str) -> bool:
        with self._lock:
            rec = self._fails.get(ip)
            if not rec:
                return False
            if rec["until"] > time.time():
                return True
            if rec["until"] > 0:
                self._fails.pop(ip, None)
            return False

    def record_failure(self, ip: str) -> None:
        with self._lock:
            rec = self._fails.setdefault(ip, {"count": 0.0, "until": 0.0})
            rec["count"] += 1
            if rec["count"] >= MAX_FAILS:
                rec["until"] = time.time() + LOCK_SECONDS
                rec["count"] = 0
                log.warning("登录失败过多，已临时封禁 %s  %d 秒", ip, LOCK_SECONDS)

    def reset_failure(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)

    def verify_password(self, password: str) -> bool:
        with self._lock:
            expected = self._data.get("hash", "")
            salt = self._data.get("salt", "")
            return bool(password) and hmac.compare_digest(_hash_password(password, salt), expected)

    def change_password(self, old_password: str, new_password: str) -> tuple[bool, str]:
        if self.env_managed:
            return False, "密码由环境变量 WEB_PASSWORD 管理，请在 docker-compose.yml 中修改并重启容器"
        if not new_password or len(new_password) < 6:
            return False, "新密码长度至少 6 位"
        with self._lock:
            if not self.verify_password(old_password):
                return False, "原密码不正确"
            self._data["salt"] = secrets.token_hex(16)
            self._data["hash"] = _hash_password(new_password, self._data["salt"])
            self._save()
            return True, "密码已更新"

    def _sign(self, payload: str) -> str:
        return hmac.new(self._data["secret"].encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def make_token(self) -> str:
        raw = json.dumps({"exp": int(time.time()) + SESSION_TTL, "nonce": secrets.token_hex(8)}, separators=(",", ":"))
        b64 = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
        return f"{b64}.{self._sign(b64)}"

    def verify_token(self, token: Optional[str]) -> bool:
        if not token or "." not in token:
            return False
        b64, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(self._sign(b64), sig):
            return False
        try:
            raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
            payload = json.loads(raw.decode("utf-8"))
            return int(payload.get("exp", 0)) > time.time()
        except Exception:
            return False
