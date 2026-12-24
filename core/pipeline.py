"""
无 Qt 依赖的刮削与整理流水线。
从 gui/scrape_worker.py 抽出等价业务逻辑，供 Web 端多线程调度复用，
桌面端仍保留原 QRunnable 实现，避免触碰既有 GUI 行为。
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import threading
import traceback
from typing import Callable, Optional

import requests

import config
from helpers.subtitle_helper import find_matching_subtitles, move_and_rename_subtitles
from helpers.template_helper import format_target_path
from lib import AdapterFactory, detail_cache, undo_journal
from lib.logger import get_logger

log = get_logger(__name__)

_thread_local = threading.local()


def _get_thread_adapter(platform_name: str, proxies: dict = None, strict_proxy: bool = False):
    key = f"{platform_name}:{strict_proxy}:{json.dumps(proxies, sort_keys=True, default=str)}"
    cache = getattr(_thread_local, "adapters", None)
    if cache is None:
        cache = _thread_local.adapters = {}
    if key not in cache:
        extra = {"strict_proxy": strict_proxy} if platform_name == "jav321" else {}
        cache[key] = AdapterFactory.create_adapter(platform_name, proxies=proxies, **extra)
    return cache[key]


def _copy_file_cancellable(src: str, dst: str, cancel_event, on_progress, file_path: str,
                           chunk_size: int = 16 * 1024 * 1024):
    total = os.path.getsize(src)
    copied = 0
    try:
        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                if cancel_event and cancel_event.is_set():
                    break
                chunk = fsrc.read(chunk_size)
                if not chunk:
                    break
                fdst.write(chunk)
                copied += len(chunk)
                if total > 0 and on_progress:
                    on_progress(file_path, f"正在跨盘复制影片... {copied * 100 // total}%")
    except Exception:
        try:
            os.remove(dst)
        except OSError:
            pass
        raise
    if cancel_event and cancel_event.is_set():
        try:
            os.remove(dst)
        except OSError:
            pass


def run_scrape_pipeline(
    file_path: str,
    code: str,
    output_dir: str,
    platform: str = "javdb",
    proxies: dict = None,
    only_scrape: bool = False,
    cached_detail: dict = None,
    extra_files: list = None,
    rename_template: str = "{actor}/{[code]} {title}",
    download_samples: bool = True,
    write_subtitle_tag: bool = True,
    conflict_resolution: str = "keep_both",
    force_refresh: bool = False,
    cancel_event=None,
    on_start: Callable[[str], None] = None,
    on_progress: Callable[[str, str], None] = None,
    on_preview: Callable[[str, dict], None] = None,
    on_finish: Callable[[str, str], None] = None,
) -> str:
    """执行单个任务的刮削与整理，返回终态字符串并触发 on_finish 回调。"""
    extra_files = extra_files if extra_files is not None else []

    def cancelled() -> bool:
        return bool(cancel_event and cancel_event.is_set())

    def emit_progress(msg: str):
        if on_progress:
            on_progress(file_path, msg)

    def finish(status: str) -> str:
        if on_finish:
            on_finish(file_path, status)
        return status

    if on_start:
        on_start(file_path)
    try:
        if cancelled():
            return finish("cancelled")
        if not code:
            return finish("未识别出番号，请双击补充。")
        if ".." in code or "/" in code or "\\" in code:
            raise PermissionError(f"安全校验失败：检测到恶意番号或路径穿越符号 ({code})")

        last_error = None
        if cached_detail:
            detail = dict(cached_detail)
            emit_progress("使用已缓存的刮削数据...")
        else:
            detail = None
            if not force_refresh:
                detail = detail_cache.get("javdb", code)
                if detail:
                    emit_progress("命中本地刮削缓存...")

            if not detail:
                try:
                    if cancelled():
                        return finish("cancelled")
                    emit_progress("正在从 JAVDB 平台刮削数据...")
                    adapter = _get_thread_adapter("javdb", proxies)
                    detail = adapter.get_video_by_code(code)
                    if detail:
                        detail_cache.put("javdb", code, detail)
                except Exception as scrape_err:
                    last_error = scrape_err
                    log.error("[JAVDB] 刮削过程中发生网络异常: %s", scrape_err)

            if not detail:
                try:
                    if cancelled():
                        return finish("cancelled")
                    emit_progress("JAVDB 刮削失败，正在降级回退至 JAV321" +
                                  (" (经代理)..." if proxies else " (直连)..."))
                    from core.proxy import get_runtime
                    adapter_fallback = _get_thread_adapter("jav321", proxies, strict_proxy=get_runtime().strict)
                    detail = adapter_fallback.get_video_by_code(code)
                    if detail:
                        detail_cache.put("javdb", code, detail)
                        emit_progress("成功从 JAV321 平台获取到刮削数据。")
                except Exception as fallback_err:
                    last_error = fallback_err
                    log.error("[JAV321] 降级刮削也失败: %s", fallback_err)

        if not detail:
            if last_error is not None:
                return finish(f"刮削失败 ({last_error})")
            return finish(f"在平台中找不到番号: {code}")

        if cancelled():
            return finish("cancelled")

        if not file_path.startswith("__virtual__:"):
            detail["magnets"] = []

        if on_preview:
            on_preview(file_path, detail)

        if only_scrape:
            return finish("scrape_success")

        if cancelled():
            return finish("cancelled")
        emit_progress("正在生成归档路径...")
        target_folder = format_target_path(rename_template, output_dir, code, detail)
        abs_target = os.path.abspath(target_folder)
        abs_output = os.path.abspath(output_dir)
        if os.path.commonpath([abs_target, abs_output]) != abs_output:
            raise PermissionError(f"安全校验失败：目标路径试图跳出根保存目录 ({abs_target})")
        os.makedirs(target_folder, exist_ok=True)

        has_subtitle_file = False
        journal_moves = []
        video_files = []
        if not file_path.startswith("__virtual__:"):
            video_files = [p for p in [file_path] + extra_files if os.path.exists(p)]
            video_files.sort()

        if video_files:
            if cancelled():
                return finish("cancelled")
            emit_progress("正在移动与重命名影片及外挂字幕...")
            for idx, v_path in enumerate(video_files):
                if cancelled():
                    return finish("cancelled")
                ext = os.path.splitext(v_path)[1]
                subs = find_matching_subtitles(v_path)
                if subs:
                    has_subtitle_file = True
                base_no_ext = os.path.splitext(os.path.basename(v_path))[0].lower()
                cd_match = re.search(r"[-_](cd\d+|[ab])$", base_no_ext)
                cd_suffix = f"-{cd_match.group(1).upper()}" if cd_match else ""
                if not cd_suffix and len(video_files) > 1:
                    cd_suffix = f"-CD{idx + 1}"
                target_video_name = f"{code}{cd_suffix}{ext}"
                target_video_path = os.path.join(target_folder, target_video_name)

                if os.path.exists(target_video_path):
                    if conflict_resolution == "skip":
                        continue
                    elif conflict_resolution == "only_meta":
                        pass
                    elif conflict_resolution == "keep_both":
                        copy_idx = 1
                        while True:
                            copy_tag = "_副本" if copy_idx == 1 else f"_副本{copy_idx}"
                            target_video_name = f"{code}{cd_suffix}{copy_tag}{ext}"
                            target_video_path = os.path.join(target_folder, target_video_name)
                            if not os.path.exists(target_video_path):
                                break
                            copy_idx += 1
                    elif conflict_resolution == "overwrite":
                        try:
                            os.remove(target_video_path)
                        except Exception:
                            pass

                if conflict_resolution != "only_meta" and os.path.abspath(v_path) != os.path.abspath(target_video_path):
                    try:
                        os.rename(v_path, target_video_path)
                    except Exception:
                        try:
                            # _copy_file_cancellable 回调签名是 on_progress(file_path, msg)，
                            # 不能传只接受 msg 的 emit_progress
                            _copy_file_cancellable(v_path, target_video_path, cancel_event,
                                                   on_progress, file_path)
                            if cancelled():
                                return finish("cancelled")
                            os.remove(v_path)
                        except Exception as move_err:
                            raise OSError(move_err.errno if hasattr(move_err, "errno") else 1,
                                          f"移动视频失败: {move_err}")
                    journal_moves.append((v_path, target_video_path))

                if subs:
                    journal_moves.extend(move_and_rename_subtitles(v_path, target_video_path, subs))

        if cancelled():
            return finish("cancelled")
        emit_progress("正在生成元数据 NFO...")
        nfo_path = os.path.join(target_folder, f"{code}.nfo")
        if os.path.commonpath([os.path.abspath(nfo_path), abs_output]) != abs_output:
            raise PermissionError(f"安全校验失败：NFO 写路径试图跳出根保存目录 ({nfo_path})")

        orig_name = os.path.basename(file_path)
        has_c_suffix = bool(
            re.search(r"(?i)[-_](ch|c)\b", orig_name)
            or re.search(r"(?<=\d)[cC]\b", orig_name)
            or "中文" in orig_name or "字幕" in orig_name
        )
        is_chinese_sub = False
        if has_c_suffix or "中文字幕" in detail.get("tags", []) or has_subtitle_file:
            is_chinese_sub = True
        tags = list(detail.get("tags", []))
        if is_chinese_sub and write_subtitle_tag and "中文字幕" not in tags:
            tags.append("中文字幕")
        rating_10 = ""
        rating_match = re.search(r"(\d+(?:\.\d+)?)", str(detail.get("rating", "")))
        if rating_match:
            rating_10 = f"{float(rating_match.group(1)) * 2:.1f}"
        nfo_data = {
            "code": code,
            "title": detail.get("title", ""),
            "date": detail.get("date", ""),
            "studio": detail.get("maker", "") or detail.get("publisher", "") or detail.get("producer", ""),
            "series": detail.get("series", ""),
            "tags": tags,
            "actors": detail.get("actors", []),
            "plot": detail.get("plot", ""),
            "rating": rating_10,
            "trailer": detail.get("preview_video", ""),
            "javdb_id": detail.get("video_id", ""),
        }
        from lib.nfo_generator import generate_nfo
        generate_nfo(nfo_data, nfo_path)

        if cancelled():
            return finish("cancelled")
        emit_progress("正在下载封面大图...")
        cover_url = detail.get("cover_url")
        if cover_url:
            r = requests.get(cover_url, timeout=10, proxies=proxies)
            if r.status_code == 200:
                if cancelled():
                    return finish("cancelled")
                with open(os.path.join(target_folder, "poster.jpg"), "wb") as f:
                    f.write(r.content)
                with open(os.path.join(target_folder, "fanart.jpg"), "wb") as f:
                    f.write(r.content)

        thumbnails = detail.get("thumbnail_images", [])
        if thumbnails and download_samples:
            if cancelled():
                return finish("cancelled")
            emit_progress(f"正在下载预览图 (0/{len(thumbnails)})...")
            extrafanart_dir = os.path.join(target_folder, "extrafanart")
            os.makedirs(extrafanart_dir, exist_ok=True)

            def download_image(args):
                idx, img_url = args
                if cancelled():
                    return False
                try:
                    r = requests.get(img_url, timeout=8, proxies=proxies)
                    if r.status_code == 200:
                        if cancelled():
                            return False
                        with open(os.path.join(extrafanart_dir, f"fanart{idx + 1}.jpg"), "wb") as f:
                            f.write(r.content)
                        return True
                except Exception as img_err:
                    log.error("下载剧照失败 %s: %s", img_url, img_err)
                return False

            completed = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                futures = [executor.submit(download_image, (idx, u)) for idx, u in enumerate(thumbnails)]
                for future in concurrent.futures.as_completed(futures):
                    if cancelled():
                        break
                    future.result()
                    completed += 1
                    emit_progress(f"正在下载预览图 ({completed}/{len(thumbnails)})...")

        if cancelled():
            return finish("cancelled")

        undo_journal.save(code, {
            "code": code,
            "file_path": file_path,
            "target_folder": target_folder,
            "moves": [list(m) for m in journal_moves],
        })
        return finish("success")

    except Exception as e:
        if cancelled():
            return finish("cancelled")
        tb_str = traceback.format_exc()
        try:
            log_path = str(config.DATA_DIR / "jav_scraper_error.log")
            with open(log_path, "a", encoding="utf-8") as log_f:
                log_f.write(f"=== Error for {file_path} ===\n{tb_str}\n\n")
        except Exception as log_err:
            log.error("写入 error.log 失败: %s", log_err)
        log.error("整理异常: %s", e)
        err_msg = str(e)
        if isinstance(e, OSError):
            if e.errno == 30:
                err_msg = "磁盘已变为只读挂载状态，请检查挂载权限"
            elif e.errno == 22:
                err_msg = "文件名过长或路径格式不受当前磁盘文件系统支持"
            elif e.errno in (1, 13):
                err_msg = f"文件被占用或无写入权限（errno={e.errno}，请检查 Docker 挂载权限）: {e}"
        return finish(f"整理异常: {err_msg}")
