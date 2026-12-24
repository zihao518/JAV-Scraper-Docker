"""
无 Qt 任务管理器：导入分组、调度、状态持久化、SSE 事件、撤销整理与空目录清理。
任务键使用容器内相对路径（/media 下），与桌面端 tasks_backup.json 完全隔离。
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import config
from core import settings
from core.pipeline import run_scrape_pipeline
from core.proxy import get_runtime_proxies
from gui import task_status as TS
from gui.folder_cleaner import clean_empty_parent_dirs, remove_empty_dir
from helpers.template_helper import format_target_path
from lib import undo_journal
from lib.code_extractor import extract_code
from lib.logger import get_logger

log = get_logger(__name__)

VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.wmv', '.mov', '.flv', '.rmvb')
TASKS_FILE = settings.CONFIG_ROOT / "web_tasks.json"
VIRTUAL_PREFIX = "__virtual__:"


class TaskManager:
    def __init__(self):
        self._lock = threading.RLock()
        self.tasks: Dict[str, Dict[str, Any]] = {}
        self._queue: List[Tuple[str, Dict[str, Any]]] = []
        self._running: Dict[str, threading.Event] = {}
        self._listeners: Set[Callable[[str, Dict[str, Any]], None]] = set()
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="jav-scrape")
        self.processed_parent_dirs: Set[str] = set()
        self._load()

    # ---------- 事件与持久化 ----------

    def subscribe(self, cb: Callable[[str, Dict[str, Any]], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.add(cb)
        return lambda: self._listeners.discard(cb)

    def _emit(self, event: str, payload: Dict[str, Any] = None) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event, payload or {})
            except Exception as e:
                log.warning("事件推送失败: %s", e)

    def _serialize(self) -> Dict[str, Any]:
        out = {}
        for tid, info in self.tasks.items():
            out[tid] = {
                "code": info.get("code", ""),
                "display_path": info.get("display_path", tid),
                "status": info.get("status", TS.WAITING),
                "detail": info.get("detail"),
                "extra_files": [settings.display_rel(p, settings.MEDIA_ROOT) for p in info.get("extra_files", [])],
                "progress_text": info.get("progress_text", ""),
            }
        return out

    def _save(self) -> None:
        try:
            settings._atomic_dump(self._serialize(), TASKS_FILE)
        except Exception as e:
            log.error("保存 Web 任务失败: %s", e)

    def _load(self) -> None:
        if not TASKS_FILE.exists():
            return
        try:
            data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            for tid, info in data.items():
                if not tid.startswith(VIRTUAL_PREFIX):
                    fp = str(settings.safe_join(settings.MEDIA_ROOT, info.get("display_path") or tid))
                    if not os.path.exists(fp):
                        continue
                else:
                    fp = tid
                status = info.get("status", TS.WAITING)
                progress = info.get("progress_text", "")
                if TS.is_running(status):
                    status = TS.WAITING
                    progress = "服务重启，任务已重置为待重试"
                extra = [str(settings.safe_join(settings.MEDIA_ROOT, p)) for p in info.get("extra_files", [])]
                self.tasks[tid] = {
                    "file_path": fp,
                    "display_path": info.get("display_path") or tid,
                    "code": info.get("code", ""),
                    "status": status,
                    "detail": info.get("detail"),
                    "extra_files": extra,
                    "progress_text": progress,
                }
            log.info("已从 %s 恢复 %d 条任务", TASKS_FILE.name, len(self.tasks))
        except Exception as e:
            log.error("恢复 Web 任务失败: %s", e)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            items = []
            for tid, info in self.tasks.items():
                items.append({
                    "id": tid,
                    "display_path": info["display_path"],
                    "code": info["code"],
                    "status": info["status"],
                    "status_text": TS.display_text(info["status"]),
                    "progress_text": info.get("progress_text", ""),
                    "detail": info.get("detail"),
                    "extra_count": len(info.get("extra_files", [])),
                    "organized_path": self._organized_path(info),
                    "virtual": tid.startswith(VIRTUAL_PREFIX),
                })
            return {
                "tasks": items,
                "running": len(self._running),
                "queued": len(self._queue),
                "settings": settings.get(),
                "cleanup_candidates": sorted(self.processed_parent_dirs),
            }

    def _organized_path(self, info: Dict[str, Any]) -> str:
        detail = info.get("detail")
        if not detail or not info.get("code"):
            return ""
        try:
            cfg = settings.get()
            folder = Path(cfg["output_dir"]).resolve()
            target = Path(format_target_path(cfg["rename_template"], str(folder), info["code"], detail)).resolve()
            if target != folder and folder not in target.parents:
                return ""
            return settings.display_rel(target, settings.OUTPUT_ROOT)
        except Exception:
            return ""

    # ---------- 导入与编辑 ----------

    def import_paths(self, rel_paths: List[str]) -> Dict[str, Any]:
        """从 /media 下的相对路径（文件或目录）导入视频，自动按番号分组并触发刮削。"""
        all_files: List[str] = []
        for rel in rel_paths:
            try:
                abs_p = settings.safe_join(settings.MEDIA_ROOT, rel)
            except ValueError as e:
                raise ValueError(str(e))
            if abs_p.is_dir():
                for root, _, files in os.walk(abs_p):
                    for f in files:
                        if f.lower().endswith(VIDEO_EXTENSIONS):
                            all_files.append(os.path.join(root, f))
            elif abs_p.is_file() and abs_p.name.lower().endswith(VIDEO_EXTENSIONS):
                all_files.append(str(abs_p))
        all_files = sorted(set(all_files))

        grouped: Dict[str, List[str]] = {}
        ungrouped: List[str] = []
        with self._lock:
            known = set(self.tasks.keys())
            for info in self.tasks.values():
                known.update(info.get("extra_files", []))
            for fp in all_files:
                if fp in known:
                    continue
                code = extract_code(os.path.basename(fp)) or ""
                if code:
                    grouped.setdefault(code.strip().upper(), []).append(fp)
                else:
                    ungrouped.append(fp)

            added: List[str] = []
            for code, files in grouped.items():
                files.sort()
                existing_tid = next((tid for tid, info in self.tasks.items() if info.get("code") == code), None)
                if existing_tid:
                    info = self.tasks[existing_tid]
                    for f in files:
                        if f != info["file_path"] and f not in info["extra_files"]:
                            info["extra_files"].append(f)
                else:
                    tid = settings.display_rel(files[0], settings.MEDIA_ROOT)
                    self.tasks[tid] = {
                        "file_path": files[0],
                        "display_path": tid,
                        "code": code,
                        "status": TS.WAITING,
                        "detail": None,
                        "extra_files": files[1:],
                        "progress_text": "",
                    }
                    added.append(tid)
            for fp in ungrouped:
                tid = settings.display_rel(fp, settings.MEDIA_ROOT)
                self.tasks[tid] = {
                    "file_path": fp,
                    "display_path": tid,
                    "code": "",
                    "status": TS.CODE_MISSING,
                    "detail": None,
                    "extra_files": [],
                    "progress_text": "",
                }
            self._save()
        self._emit("tasks_changed")
        if added:
            self._enqueue(added, only_scrape=True)
        return {"added": len(added) + len(ungrouped), "scraping": len(added)}

    def add_virtual_code(self, code: str) -> str:
        code = (code or "").strip().upper()
        if not code or ".." in code or "/" in code or "\\" in code:
            raise ValueError("番号格式非法")
        tid = f"{VIRTUAL_PREFIX}{code}"
        with self._lock:
            if tid not in self.tasks:
                self.tasks[tid] = {
                    "file_path": tid,
                    "display_path": code,
                    "code": code,
                    "status": TS.WAITING,
                    "detail": None,
                    "extra_files": [],
                    "progress_text": "",
                }
                self._save()
            else:
                self.tasks[tid]["status"] = TS.WAITING
        self._emit("tasks_changed")
        self._enqueue([tid], only_scrape=True)
        return tid

    def update_code(self, task_id: str, code: str) -> None:
        code = (code or "").strip().upper()
        if ".." in code or "/" in code or "\\" in code:
            raise ValueError("番号格式非法")
        with self._lock:
            info = self.tasks.get(task_id)
            if not info:
                raise KeyError("任务不存在")
            info["code"] = code
            info["detail"] = None
            info["status"] = TS.SCRAPING if code else TS.CODE_MISSING
            info["progress_text"] = ""
            self._save()
        self._emit("tasks_changed")
        if code:
            self._enqueue([task_id], only_scrape=True)

    def remove_task(self, task_id: str) -> None:
        cancel = self._running.get(task_id)
        if cancel:
            cancel.set()
        with self._lock:
            self.tasks.pop(task_id, None)
            self._queue = [(tid, job) for tid, job in self._queue if tid != task_id]
            self._save()
        self._emit("tasks_changed")

    def clear_tasks(self) -> None:
        for ev in list(self._running.values()):
            ev.set()
        with self._lock:
            self._queue.clear()
            self.tasks.clear()
            self.processed_parent_dirs.clear()
            self._save()
        self._emit("tasks_changed")

    # ---------- 调度与流水线 ----------

    def _enqueue(self, task_ids: List[str], only_scrape: bool,
                 conflict_resolution: Optional[str] = None, force_refresh: bool = False) -> None:
        cfg = settings.get()
        job = {
            "only_scrape": only_scrape,
            "output_dir": cfg["output_dir"],
            "rename_template": cfg["rename_template"],
            "download_samples": bool(cfg["download_samples"]),
            "write_subtitle_tag": bool(cfg["write_subtitle_tag"]),
            "conflict_resolution": conflict_resolution or cfg["conflict_resolution"],
            "force_refresh": force_refresh,
            "proxies": get_runtime_proxies(),
        }
        with self._lock:
            for tid in task_ids:
                info = self.tasks.get(tid)
                if not info or not info.get("code") or tid in self._running or any(q[0] == tid for q in self._queue):
                    continue
                info["status"] = TS.SCRAPING if only_scrape else TS.ORGANIZING
                info["progress_text"] = "排队中..."
                self._queue.append((tid, {**job, "cached_detail": info.get("detail")}))
            self._save()
        self._emit("tasks_changed")
        self._pump()

    def _pump(self) -> None:
        with self._lock:
            concurrency = max(1, min(8, int(settings.get().get("scrape_concurrency", 3))))
            while len(self._running) < concurrency and self._queue:
                tid, job = self._queue.pop(0)
                ev = threading.Event()
                self._running[tid] = ev
                self._executor.submit(self._run_job, tid, job, ev)

    def _run_job(self, task_id: str, job: Dict[str, Any], cancel_event: threading.Event) -> None:
        try:
            with self._lock:
                info = self.tasks.get(task_id)
                if not info:
                    return
                file_path = info["file_path"]
                code = info["code"]
                extra_files = list(info.get("extra_files", []))
                cached_detail = job.get("cached_detail")

            def on_progress(_fp, msg):
                with self._lock:
                    cur = self.tasks.get(task_id)
                    if cur:
                        cur["progress_text"] = msg
                self._emit("progress", {"id": task_id, "message": msg})

            def on_preview(_fp, detail):
                with self._lock:
                    cur = self.tasks.get(task_id)
                    if cur:
                        cur["detail"] = detail
                self._emit("tasks_changed")

            def on_finish(_fp, result):
                with self._lock:
                    cur = self.tasks.get(task_id)
                    if cur:
                        cur.pop("progress_text", None)
                        if result == "success":
                            cur["status"] = TS.ORGANIZED
                            if not file_path.startswith(VIRTUAL_PREFIX):
                                self.processed_parent_dirs.add(os.path.dirname(file_path))
                                for ef in extra_files:
                                    self.processed_parent_dirs.add(os.path.dirname(ef))
                        elif result == "scrape_success":
                            cur["status"] = TS.SCRAPED
                        elif result == "cancelled":
                            cur["status"] = TS.CANCELLED
                        else:
                            cur["status"] = TS.failed(result)
                        self._save()
                self._emit("tasks_changed")

            run_scrape_pipeline(
                file_path=file_path,
                code=code,
                output_dir=job["output_dir"],
                platform="javdb",
                proxies=job["proxies"],
                only_scrape=job["only_scrape"],
                cached_detail=cached_detail,
                extra_files=extra_files,
                rename_template=job["rename_template"],
                download_samples=job["download_samples"],
                write_subtitle_tag=job["write_subtitle_tag"],
                conflict_resolution=job["conflict_resolution"],
                force_refresh=job["force_refresh"],
                cancel_event=cancel_event,
                on_progress=on_progress,
                on_preview=on_preview,
                on_finish=on_finish,
            )
        except Exception as e:
            log.error("任务执行异常 %s: %s", task_id, e)
            with self._lock:
                cur = self.tasks.get(task_id)
                if cur:
                    cur["status"] = TS.failed(str(e))
                    self._save()
            self._emit("tasks_changed")
        finally:
            with self._lock:
                self._running.pop(task_id, None)
            self._emit("tasks_changed")
            self._pump()

    def scrape_all(self, force: bool = False) -> int:
        with self._lock:
            todo = [tid for tid, info in self.tasks.items()
                    if info.get("code") and (force or info.get("status") not in (TS.SCRAPED, TS.ORGANIZED))]
        self._enqueue(todo, only_scrape=True, force_refresh=force)
        return len(todo)

    def organize_all(self, conflict_resolution: Optional[str] = None) -> int:
        with self._lock:
            todo = [tid for tid, info in self.tasks.items() if info.get("code")]
        self._enqueue(todo, only_scrape=False, conflict_resolution=conflict_resolution)
        return len(todo)

    def retry_failed(self) -> int:
        with self._lock:
            scrape_ids, organize_ids = [], []
            for tid, info in self.tasks.items():
                if TS.is_failed(info.get("status", "")) or info.get("status") == TS.CANCELLED:
                    info["status"] = TS.WAITING
                    (organize_ids if info.get("detail") else scrape_ids).append(tid)
            self._save()
        self._emit("tasks_changed")
        self._enqueue(scrape_ids, only_scrape=True)
        self._enqueue(organize_ids, only_scrape=False)
        return len(scrape_ids) + len(organize_ids)

    # ---------- 撤销整理与空目录清理 ----------

    def undo_organize(self, code: str) -> Tuple[bool, str]:
        record = undo_journal.load(code)
        if not record:
            return False, "没有找到该番号的整理记录"
        moves = record.get("moves", [])
        target_folder = record.get("target_folder", "")
        try:
            safe_target = str(settings.safe_join(settings.OUTPUT_ROOT,
                                                 settings.display_rel(target_folder, settings.OUTPUT_ROOT)))
            if not os.path.isdir(safe_target):
                return False, "目标归档目录不存在，无法撤销"
            for dst, src in reversed(moves):
                src = str(settings.safe_join(settings.MEDIA_ROOT,
                                             settings.display_rel(src, settings.MEDIA_ROOT)))
                dst = str(settings.safe_join(settings.OUTPUT_ROOT,
                                             settings.display_rel(dst, settings.OUTPUT_ROOT)))
                if os.path.exists(dst):
                    os.makedirs(os.path.dirname(src), exist_ok=True)
                    shutil.move(dst, src)
            for name in ("extrafanart",):
                extra_dir = os.path.join(safe_target, name)
                if os.path.isdir(extra_dir):
                    shutil.rmtree(extra_dir)
            for name in (f"{code}.nfo", "poster.jpg", "fanart.jpg"):
                p = os.path.join(safe_target, name)
                if os.path.isfile(p):
                    os.remove(p)
            try:
                os.rmdir(safe_target)
            except OSError:
                pass
            undo_journal.delete(code)
            with self._lock:
                for info in self.tasks.values():
                    if info.get("code") == code:
                        info["status"] = TS.SCRAPED
                        break
                self._save()
            self._emit("tasks_changed")
            return True, "撤销整理完成"
        except Exception as e:
            log.error("撤销整理失败 %s: %s", code, e)
            return False, f"撤销失败: {e}"

    def cleanup_candidates(self) -> List[str]:
        with self._lock:
            dirs = set(self.processed_parent_dirs)
        return [settings.display_rel(d, settings.MEDIA_ROOT) for d in clean_empty_parent_dirs(dirs)]

    def cleanup_empty_dirs(self, rel_dirs: List[str]) -> int:
        removed = 0
        for rel in rel_dirs:
            try:
                abs_dir = str(settings.safe_join(settings.MEDIA_ROOT, rel))
            except ValueError:
                continue
            if remove_empty_dir(abs_dir):
                removed += 1
                with self._lock:
                    self.processed_parent_dirs.discard(abs_dir)
        with self._lock:
            self._save()
        self._emit("tasks_changed")
        return removed
