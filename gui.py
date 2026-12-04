#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Apple 风格 Bento Grid 毛玻璃图形界面（基于 Edge WebView2 / pywebview）。"""
import os
import sys
import json
import ctypes
import threading
from datetime import datetime

import webview

from core import run, match_site_smart
from engine import VIDEOS_ROOT, app_dir
from registry import match_site, classify, normalize_url, load_rules
from indexer import (
    list_indexes, load_index, delete_index, index_stats,
    item_year, index_years,
    build_or_update_index, build_or_update_batch, parse_actor_entries,
    import_urls_to_index, download_index, fill_index_dates, fill_all_index_dates, actor_output_dir,
    warm_index_media,
)

HERE = app_dir()
HISTORY_FILE = os.path.join(HERE, "history.json")
CONFIG_FILE = os.path.join(HERE, "ui_config.json")
WINDOW_TITLE = "通用视频下载器"


def _resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, name)
    if os.path.isfile(p):
        return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def _detect_system_theme():
    if sys.platform == "win32":
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
                return "light" if int(val) == 1 else "dark"
        except Exception:
            pass
    return "dark"


def _apply_win_titlebar_by_title(title, dark=True):
    if sys.platform != "win32":
        return
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, title)
        if not hwnd:
            return
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
    except Exception:
        pass


class BackendAPI:
    """暴露给前端 web_ui.html 的全部线程安全后端接口。"""

    def __init__(self):
        self._window = None
        self._lock = threading.Lock()
        self.logs = []
        self.history = self._load_history()

        cfg = self._load_config()
        mode = cfg.get("theme_mode")
        if mode not in ("auto", "dark", "light"):
            legacy = cfg.get("theme")
            mode = legacy if legacy in ("dark", "light") else "auto"
        self.theme_mode = mode
        self._last_effective_theme = self._effective_theme()

        # 下载工作台状态
        self.dl_busy = False
        self.dl_cancel = threading.Event()
        self.dl_items = []
        self.dl_ver = 0
        self.dl_cur = 0
        self.dl_total = 0
        self.dl_ok = 0
        self.dl_skip = 0
        self.dl_fail = 0
        self.current_urls = []

        # 演员索引库状态
        self.idx_busy = False
        self.idx_cancel = threading.Event()
        self.idx_ver = 0
        self.idx_focus_id = None
        self.idx_prog_val = 0
        self.idx_prog_max = 1
        self.idx_prog_text = "0 / 0"
        self.idx_live = "粘贴演员主页链接，自动识别总页数并并发建库"
        self.idx_error = ""

        # 后台预热直链状态（独立于 idx_busy，边预热边下载）
        self.warm_busy = False
        self.warm_cancel = threading.Event()
        self.warm_auto = bool(cfg.get("warm_auto", True))  # 建库后自动预热，可配置关闭

        self.status_text = "就绪"

    def attach_window(self, window):
        self._window = window

    # ------------------------------------------------------------------
    # 配置 / 主题 / 剪贴板 / 目录
    # ------------------------------------------------------------------
    def _effective_theme(self):
        return _detect_system_theme() if self.theme_mode == "auto" else self.theme_mode

    def _load_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_config(self, cfg):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def get_boot_info(self):
        eff = self._effective_theme()
        _apply_win_titlebar_by_title(WINDOW_TITLE, dark=(eff == "dark"))
        return {
            "outdir": VIDEOS_ROOT,
            "theme_mode": self.theme_mode,
            "theme_effective": eff,
            "idx_count": len(list_indexes()),
            "sites_count": len(load_rules()),
            "hist_count": len(self.history),
        }

    def cycle_theme(self):
        order = ("auto", "dark", "light")
        self.theme_mode = order[(order.index(self.theme_mode) + 1) % len(order)]
        eff = self._effective_theme()
        self._last_effective_theme = eff
        self._save_config({"theme_mode": self.theme_mode, "theme": eff})
        _apply_win_titlebar_by_title(WINDOW_TITLE, dark=(eff == "dark"))
        return {"mode": self.theme_mode, "effective": eff}

    def get_clipboard(self):
        try:
            import pyperclip
            return pyperclip.paste() or ""
        except Exception:
            try:
                import tkinter as tk
                r = tk.Tk()
                r.withdraw()
                txt = r.clipboard_get()
                r.destroy()
                return txt
            except Exception:
                return ""

    def set_clipboard(self, text):
        try:
            import pyperclip
            pyperclip.copy(str(text or ""))
            return True
        except Exception:
            return False

    def pick_dir(self, current=""):
        if not self._window:
            return ""
        try:
            dlg_type = getattr(webview, "FileDialog", None)
            folder_flag = dlg_type.FOLDER if dlg_type else webview.FOLDER_DIALOG
            init_dir = current if (current and os.path.isdir(current)) else os.path.expanduser("~")
            res = self._window.create_file_dialog(folder_flag, directory=init_dir)
            if res and len(res) > 0:
                return res[0]
        except Exception:
            pass
        return ""

    def open_dir(self, path):
        if path and os.path.isdir(path):
            os.startfile(path)
            return {"ok": True}
        return {"error": "目录不存在: " + str(path)}

    def open_file_dir(self, path):
        if path and os.path.isfile(path):
            os.startfile(os.path.dirname(path))
            return {"ok": True}
        if path and os.path.isdir(path):
            os.startfile(path)
            return {"ok": True}
        return {"ok": False}

    # ------------------------------------------------------------------
    # 日志与状态轮询
    # ------------------------------------------------------------------
    def _emit_log(self, msg):
        with self._lock:
            self.logs.append(str(msg))
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]

    def clear_logs(self):
        with self._lock:
            self.logs = []
        return True

    def poll_state(self, log_cursor=0):
        eff = self._effective_theme()
        if eff != self._last_effective_theme:
            self._last_effective_theme = eff
            _apply_win_titlebar_by_title(WINDOW_TITLE, dark=(eff == "dark"))

        with self._lock:
            new_logs = self.logs[log_cursor:] if log_cursor < len(self.logs) else []
            cursor = len(self.logs)
            err = self.idx_error
            self.idx_error = ""
            focus_id = self.idx_focus_id
            return {
                "theme_mode": self.theme_mode,
                "theme_effective": eff,
                "status_text": self.status_text,
                "stopping": (self.dl_busy and self.dl_cancel.is_set()) or (self.idx_busy and self.idx_cancel.is_set()),
                "logs": new_logs,
                "log_cursor": cursor,
                "dl_busy": self.dl_busy,
                "dl_items": list(self.dl_items),
                "dl_ver": self.dl_ver,
                "dl_cur": self.dl_cur,
                "dl_total": self.dl_total,
                "dl_ok": self.dl_ok,
                "dl_skip": self.dl_skip,
                "dl_fail": self.dl_fail,
                "idx_busy": self.idx_busy,
                "warm_busy": self.warm_busy,
                "warm_auto": self.warm_auto,
                "idx_ver": self.idx_ver,
                "idx_focus_id": focus_id,
                "idx_prog_val": self.idx_prog_val,
                "idx_prog_max": self.idx_prog_max,
                "idx_prog_text": self.idx_prog_text,
                "idx_live": self.idx_live,
                "idx_error": err,
                "idx_count": len(list_indexes()),
                "sites_count": len(load_rules()),
                "hist_count": len(self.history),
            }

    # ------------------------------------------------------------------
    # 下载工作台接口
    # ------------------------------------------------------------------
    def _parse_urls(self, raw):
        return [normalize_url(x.strip()) for x in (raw or "").splitlines() if x.strip()]

    def detect_url(self, raw, silent=False):
        urls = self._parse_urls(raw)
        if not urls:
            return None
        u = urls[0]
        rule, u, detected = match_site_smart(u, logfn=self._emit_log)
        kind = classify(u, rule)
        if not silent:
            self._emit_log("[识别] %s -> %s / %s / %s" % (u, rule["site"], rule.get("adapter"), kind))
        return {
            "site": rule["site"],
            "adapter": rule.get("adapter", "generic"),
            "kind": kind,
            "note": rule.get("note", ""),
            "auto_detected": bool(detected and detected[0] != "generic"),
        }

    def start_download(self, raw, pages_str, workers_str, quality, outdir, do_download):
        if self.dl_busy:
            return {"error": "已有下载任务运行中"}
        urls = self._parse_urls(raw)
        if not urls:
            return {"error": "请先粘贴至少一个视频网址"}

        rp = (str(pages_str) or "").strip().lower()
        if rp in ("", "0", "全部", "all", "auto", "自动"):
            pages = 0
        else:
            try:
                pages = max(1, int(rp))
            except ValueError:
                pages = 0
        try:
            workers = max(1, min(64, int(workers_str or 32)))
        except ValueError:
            workers = 32
        outdir = (outdir or "").strip() or VIDEOS_ROOT

        self.dl_cancel.clear()
        self._cf_reset()
        self.dl_busy = True
        self.current_urls = urls
        self.status_text = "运行中 · 共 %d 个链接" % len(urls)

        def on_event(*args):
            kind = args[0]
            with self._lock:
                if kind == "items":
                    items = args[1]
                    self.dl_items = [
                        {"title": it.get("title", "")[:80], "site": it.get("site", ""),
                         "status": "pending", "path": ""}
                        for it in items
                    ]
                    self.dl_total = len(items)
                    self.dl_cur = 0
                    self.dl_ok = self.dl_skip = self.dl_fail = 0
                    self.dl_ver += 1
                elif kind == "progress":
                    _, idx, total, title, status, path = args
                    if 1 <= idx <= len(self.dl_items):
                        self.dl_items[idx - 1]["status"] = status
                        self.dl_items[idx - 1]["path"] = path
                    self.dl_cur = idx
                    self.dl_total = total
                    self.dl_ok = sum(1 for x in self.dl_items if x["status"] == "ok")
                    self.dl_skip = sum(1 for x in self.dl_items if x["status"] == "skip")
                    self.dl_fail = sum(1 for x in self.dl_items if x["status"] == "fail")
                    self.dl_ver += 1
                elif kind == "done":
                    _, ok, skip, fail = args
                    self.dl_ok, self.dl_skip, self.dl_fail = ok, skip, fail
                    if self.current_urls:
                        self._save_history(self.current_urls[0], ok, skip, fail)

        def job():
            try:
                for u in urls:
                    if self.dl_cancel.is_set():
                        break
                    self._emit_log("=" * 68)
                    try:
                        run(u, pages=pages, seg_workers=workers, quality=quality,
                            outdir=outdir, probe=not do_download,
                            logfn=self._emit_log, eventfn=on_event)
                    except Exception as ex:
                        self._emit_log("[异常] %s: %s" % (type(ex).__name__, str(ex)[:200]))
                        on_event("done", 0, 0, 1)
            finally:
                with self._lock:
                    self.dl_busy = False
                    self.status_text = "已停止" if self.dl_cancel.is_set() else "就绪"

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    def stop_download(self):
        self.dl_cancel.set()
        self._emit_log("[停止] 已请求停止，当前视频完成后退出")
        self.status_text = "正在停止…"
        return True

    # ------------------------------------------------------------------
    # 演员索引库接口
    # ------------------------------------------------------------------
    def list_indexes(self):
        out = []
        for d in list_indexes():
            st = index_stats(d)
            out.append({
                "id": d["id"],
                "actor": d.get("actor", ""),
                "site": d.get("site", ""),
                "total": st["total"],
                "done": st["done"],
                "fail": st["fail"],
                "updated_at": d.get("updated_at", ""),
            })
        return out

    def get_index_detail(self, index_id):
        d = load_index(index_id)
        if not d:
            return None
        years, unk = index_years(d)
        items = []
        for idx, it in enumerate(d.get("items", [])):
            items.append({
                "idx": idx,
                "title": it.get("title", ""),
                "date": it.get("date", ""),
                "year": item_year(it),
                "status": it.get("status", "pending"),
                "page_url": it.get("page_url", ""),
                "local_path": it.get("local_path", ""),
            })
        return {
            "id": d["id"],
            "actor": d.get("actor", ""),
            "site": d.get("site", ""),
            "source_url": d.get("source_url", ""),
            "total": len(items),
            "years": years,
            "unknown_year": unk,
            "items": items,
        }

    def _on_index_event(self, *args):
        kind = args[0]
        with self._lock:
            if kind == "index_build_progress":
                _, pg, total_pg, cnt = args
                if total_pg and total_pg > 0:
                    self.idx_prog_val, self.idx_prog_max = pg, total_pg
                    self.idx_prog_text = "%d / %d 页" % (pg, total_pg)
                    self.idx_live = "正在自动索引第 %d / %d 页，已累计收录 %d 部…" % (pg, total_pg, cnt)
                    self.status_text = "自动索引 %d/%d 页 (%d 部)" % (pg, total_pg, cnt)
                else:
                    self.idx_prog_text = "第 %d 页" % pg
                    self.idx_live = "正在自动索引第 %d 页，已累计收录 %d 部…" % (pg, cnt)
                    self.status_text = "自动索引第 %d 页 (%d 部)" % (pg, cnt)
            elif kind == "index_built":
                _, data, added = args
                self.idx_busy = False
                self.idx_focus_id = data["id"]
                self.idx_ver += 1
                self.idx_prog_val, self.idx_prog_max = 1, 1
                self.idx_prog_text = "%d 部" % len(data.get("items", []))
                self.idx_live = "索引完成 [%s]：共 %d 部（新增 %d 部）" % (
                    data.get("actor", ""), len(data.get("items", [])), added
                )
                self.status_text = "就绪"
            elif kind == "index_warm_progress":
                _, index_id, done, total, ok, fail = args
                self.idx_prog_val, self.idx_prog_max = done, max(1, total)
                self.idx_prog_text = "%d / %d" % (done, total)
                self.idx_live = "预热直链 · 已解析 %d/%d（成功%d 失败%d）…" % (done, total, ok, fail)
                self.status_text = "预热直链 %d/%d" % (done, total)
                self.idx_focus_id = index_id
                self.idx_ver += 1
            elif kind == "index_warm_done":
                _, index_id, ok, fail, total = args
                self.idx_live = "预热直链完成：缓存 %d / %d 部（失败 %d）" % (ok, total, fail)
                self.status_text = "已停止" if (self.idx_cancel.is_set() or self.warm_cancel.is_set()) else "就绪"
                self.idx_focus_id = index_id
                self.idx_ver += 1
            elif kind == "index_batch_progress":
                _, done_c, total_c, actor_hint, pg, total_pg, cnt = args
                self.idx_prog_val, self.idx_prog_max = done_c, max(1, total_c)
                self.idx_prog_text = "%d / %d 位" % (done_c, total_c)
                if pg > 0:
                    pg_txt = "%d/%d页" % (pg, total_pg) if total_pg else "第%d页" % pg
                    self.idx_live = "并发索引 (%d/%d) · [%s] %s · 已收录 %d 部…" % (
                        done_c, total_c, actor_hint[:24], pg_txt, cnt
                    )
                self.status_text = "并发索引 %d/%d 位演员…" % (done_c, total_c)
            elif kind == "index_batch_item_done":
                _, data, added, done_c, total_c = args
                self.idx_focus_id = data["id"]
                self.idx_ver += 1
                self.idx_prog_val, self.idx_prog_max = done_c, max(1, total_c)
                self.idx_prog_text = "%d / %d 位" % (done_c, total_c)
                self.idx_live = "已完成 (%d/%d) [%s]：共 %d 部（新增 %d 部）" % (
                    done_c, total_c, data.get("actor", ""), len(data.get("items", [])), added
                )
            elif kind == "index_batch_done":
                _, ok_c, fail_c, total_added, last_id = args
                self.idx_busy = False
                if last_id:
                    self.idx_focus_id = last_id
                self.idx_ver += 1
                self.idx_live = "批量索引完成：成功 %d 位 / 失败 %d 位（新增 %d 部）" % (
                    ok_c, fail_c, total_added
                )
                self.status_text = "已停止" if self.idx_cancel.is_set() else "就绪"
            elif kind == "index_progress":
                _, index_id, step, total, item_idx, item, ok, skip, fail = args
                self.idx_prog_val, self.idx_prog_max = step, max(1, total)
                self.idx_prog_text = "%d / %d" % (step, total)
                self.idx_live = "[%d/%d] %s -> %s" % (
                    step, total, item.get("title", "")[:45], item.get("status", "")
                )
                self.status_text = "批量下载 %d/%d (成功%d 失败%d)" % (step, total, ok, fail)
                self.idx_focus_id = index_id
                self.idx_ver += 1
            elif kind == "index_done":
                _, index_id, ok, skip, fail = args
                self.idx_busy = False
                self.idx_focus_id = index_id
                self.idx_ver += 1
                self.idx_live = "批量下载结束：成功 %d | 跳过 %d | 失败 %d" % (ok, skip, fail)
                self.status_text = "已停止" if self.idx_cancel.is_set() else "就绪"
                d = load_index(index_id)
                if d:
                    self._save_history("[演员索引] " + d.get("actor", ""), ok, skip, fail)
            elif kind == "index_dates_progress":
                _, index_id, tagged, total, probes = args
                self.idx_prog_val, self.idx_prog_max = tagged, max(1, total)
                self.idx_prog_text = "%d / %d" % (tagged, total)
                self.idx_live = "二分法标年份 · 已查 %d 个详情页 · 已标注 %d / %d 部…" % (probes, tagged, total)
                self.status_text = "二分标年份 %d/%d (查%d页)" % (tagged, total, probes)
                self.idx_focus_id = index_id
                self.idx_ver += 1
            elif kind == "index_dates_done":
                _, index_id, filled, total = args
                self.idx_busy = False
                self.idx_focus_id = index_id
                self.idx_ver += 1
                self.idx_live = "二分法年份标注完成：共标注 %d / %d 部" % (filled, total)
                self.status_text = "已停止" if self.idx_cancel.is_set() else "就绪"
            elif kind == "index_dates_batch_progress":
                _, done_c, total_c, actor_name, tagged, tot, probes = args
                self.idx_prog_val, self.idx_prog_max = done_c, max(1, total_c)
                self.idx_prog_text = "%d / %d 位" % (done_c, total_c)
                self.idx_live = "并发补年份 (%d/%d 位) · [%s] 已标注 %d/%d 部 (查%d页)…" % (
                    done_c, total_c, actor_name[:20], tagged, tot, probes
                )
                self.status_text = "并发补年份 %d/%d 位…" % (done_c, total_c)
            elif kind == "index_dates_batch_item_done":
                _, index_id, actor_name, tagged, done_c, total_c = args
                self.idx_prog_val, self.idx_prog_max = done_c, max(1, total_c)
                self.idx_prog_text = "%d / %d 位" % (done_c, total_c)
                self.idx_focus_id = index_id
                self.idx_ver += 1
                self.idx_live = "已完成 (%d/%d 位) [%s]：标注 %d 部" % (
                    done_c, total_c, actor_name[:24], tagged
                )
            elif kind == "index_dates_batch_done":
                _, ok_c, fail_c, total_tagged = args
                self.idx_busy = False
                self.idx_ver += 1
                self.idx_live = "全部补年份完成：成功 %d / 失败 %d 位（累计标注 %d 部）" % (
                    ok_c, fail_c, total_tagged
                )
                self.status_text = "已停止" if self.idx_cancel.is_set() else "就绪"

    def _cf_reset(self):
        """开始新任务时清除浏览器绕过停止信号。"""
        try:
            import cf_bypass
            cf_bypass.reset_abort()
        except Exception:
            pass

    def _run_entries_build(self, entries, rebuild=True):
        if self.idx_busy:
            return {"error": "已有索引任务运行中"}
        if not entries:
            return {"error": "请先粘贴一个或多个演员主页链接"}
        self.idx_cancel.clear()
        self._cf_reset()
        self.idx_busy = True
        self.idx_prog_val = 0
        self.idx_prog_max = max(1, len(entries))

        if len(entries) == 1:
            actor, url = entries[0]
            self.idx_prog_text = "探测中…"
            self.idx_live = "正在自动识别总页数并抓取全部视频…"
            self.status_text = "正在自动索引全部页…"

            def job_one():
                try:
                    data, added = build_or_update_index(
                        url, actor_name=actor, max_pages=0, rebuild=rebuild,
                        logfn=self._emit_log, cancel_event=self.idx_cancel,
                        progress_fn=lambda pg, total, cnt: self._on_index_event("index_build_progress", pg, total, cnt),
                    )
                    self._on_index_event("index_built", data, added)
                    if self.warm_auto and not self.idx_cancel.is_set():
                        self.start_warm_media(data["id"], quality="low")
                except Exception as ex:
                    msg = str(ex)[:200]
                    self._emit_log("[异常] 建立索引失败: " + msg)
                    with self._lock:
                        self.idx_busy = False
                        self.status_text = "就绪"
                        self.idx_live = "操作失败: " + msg
                        self.idx_error = (
                            msg + "（该站点开启了 Cloudflare 防护，无法直接 HTTP 抓取）"
                            if "403" in msg else msg
                        )

            threading.Thread(target=job_one, daemon=True).start()
        else:
            self.idx_prog_text = "0 / %d 位" % len(entries)
            self.idx_live = "正在并发索引 %d 位演员的全部页…" % len(entries)
            self.status_text = "并发索引 %d 位演员…" % len(entries)

            def job_batch():
                try:
                    build_or_update_batch(
                        entries, max_workers=3, rebuild=rebuild, logfn=self._emit_log,
                        cancel_event=self.idx_cancel, eventfn=self._on_index_event,
                    )
                except Exception as ex:
                    msg = str(ex)[:200]
                    self._emit_log("[异常] 批量索引失败: " + msg)
                    with self._lock:
                        self.idx_busy = False
                        self.status_text = "就绪"
                        self.idx_error = msg

            threading.Thread(target=job_batch, daemon=True).start()
        return {"ok": True}

    def start_build_index(self, raw):
        return self._run_entries_build(parse_actor_entries(raw))

    def update_index(self, index_id):
        d = load_index(index_id)
        if not d or not d.get("source_url"):
            return {"error": "该索引缺少源页面网址"}
        return self._run_entries_build([(d.get("actor", ""), d["source_url"])], rebuild=False)

    def update_all_indexes(self):
        entries = [(d.get("actor", ""), d.get("source_url", ""))
                   for d in list_indexes() if d.get("source_url")]
        if not entries:
            return {"error": "当前没有可更新的演员索引"}
        return self._run_entries_build(entries, rebuild=False)

    def delete_index(self, index_id):
        delete_index(index_id)
        with self._lock:
            self.idx_ver += 1
        return {"ok": True}

    def import_clipboard_index(self, actor_name=""):
        txt = self.get_clipboard()
        urls = [x.strip() for x in txt.splitlines() if x.strip()]
        if not urls:
            return {"error": "剪贴板为空，请先复制一批视频网址"}
        try:
            data, added = import_urls_to_index(actor_name or "未命名演员", urls, logfn=self._emit_log)
            with self._lock:
                self.idx_focus_id = data["id"]
                self.idx_ver += 1
            return {"id": data["id"], "actor": data["actor"], "added": added}
        except Exception as ex:
            return {"error": str(ex)}

    def start_download_index(self, index_id, year_filter, quality, workers_str, outdir, only_failed):
        if self.idx_busy:
            return {"error": "已有索引任务运行中"}
        # 下载优先：预热占用同一个浏览器 Worker，先暂停预热避免下载排队卡住
        if self.warm_busy:
            self.warm_cancel.set()
            self._emit_log("[调度] 开始下载，已暂停后台预热（可稍后手动继续）")
        try:
            workers = max(1, min(64, int(workers_str or 32)))
        except ValueError:
            workers = 32
        outdir = (outdir or "").strip() or VIDEOS_ROOT
        self.idx_cancel.clear()
        self._cf_reset()
        self.idx_busy = True
        self.idx_live = "正在启动批量下载…"
        self.status_text = "正在批量下载演员索引…"

        def job():
            try:
                download_index(
                    index_id, outdir=outdir, seg_workers=workers, quality=quality or "low",
                    only_failed=bool(only_failed), year_filter=year_filter,
                    logfn=self._emit_log, cancel_event=self.idx_cancel, eventfn=self._on_index_event,
                )
            except Exception as ex:
                msg = str(ex)[:200]
                self._emit_log("[异常] 索引下载失败: " + msg)
                with self._lock:
                    self.idx_busy = False
                    self.status_text = "就绪"
                    self.idx_error = msg

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    def start_warm_media(self, index_id, quality=None):
        """后台预热直链：解析缺 media_url 的条目并缓存，边预热边可下载。"""
        if self.warm_busy:
            return {"error": "已有预热任务运行中"}
        if not index_id:
            return {"error": "请先选择一个演员索引"}
        quality = quality or "low"
        self.warm_cancel.clear()
        self._cf_reset()
        self.warm_busy = True

        def job():
            try:
                warm_index_media(
                    index_id, quality=quality, max_workers=4,
                    logfn=self._emit_log, cancel_event=self.warm_cancel,
                    eventfn=self._on_index_event,
                )
            except Exception as ex:
                self._emit_log("[异常] 预热直链失败: " + str(ex)[:200])
            finally:
                with self._lock:
                    self.warm_busy = False
                    self.idx_ver += 1

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    def set_warm_auto(self, enabled):
        self.warm_auto = bool(enabled)
        try:
            cfg = self._load_config()
            cfg["warm_auto"] = self.warm_auto
            self._save_config(cfg)
        except Exception:
            pass
        return {"ok": True, "warm_auto": self.warm_auto}

    def start_fill_dates(self, index_id):
        if self.idx_busy:
            return {"error": "已有索引任务运行中"}
        self.idx_cancel.clear()
        self._cf_reset()
        self.idx_busy = True
        self.idx_prog_val, self.idx_prog_max = 0, 1
        self.idx_prog_text = "准备中…"
        self.idx_live = "正在为缺少日期的视频补全年份…"
        self.status_text = "正在补全视频年份…"

        def job():
            try:
                fill_index_dates(
                    index_id, logfn=self._emit_log,
                    cancel_event=self.idx_cancel, eventfn=self._on_index_event,
                )
            except Exception as ex:
                msg = str(ex)[:200]
                self._emit_log("[异常] 补全年份失败: " + msg)
                with self._lock:
                    self.idx_busy = False
                    self.status_text = "就绪"
                    self.idx_error = msg

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    def start_fill_all_dates(self):
        if self.idx_busy:
            return {"error": "已有索引任务运行中"}
        self.idx_cancel.clear()
        self._cf_reset()
        self.idx_busy = True
        self.idx_prog_val, self.idx_prog_max = 0, 1
        self.idx_prog_text = "准备中…"
        self.idx_live = "正在并发为所有缺少日期的演员补全年份…"
        self.status_text = "并发补全全部演员年份…"

        def job():
            try:
                fill_all_index_dates(
                    max_workers=3, logfn=self._emit_log,
                    cancel_event=self.idx_cancel, eventfn=self._on_index_event,
                )
            except Exception as ex:
                msg = str(ex)[:200]
                self._emit_log("[异常] 批量补全年份失败: " + msg)
                with self._lock:
                    self.idx_busy = False
                    self.status_text = "就绪"
                    self.idx_error = msg

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    def stop_index_task(self):
        self.idx_cancel.set()
        self.warm_cancel.set()
        self.dl_cancel.set()
        try:
            import cf_bypass
            cf_bypass.abort()  # 中断浏览器等待/丢弃排队任务
        except Exception:
            pass
        self.idx_live = "正在停止，当前任务处理完成后退出…"
        self.status_text = "正在停止…"
        return True

    def open_actor_dir(self, index_id, outdir=""):
        d = load_index(index_id)
        if not d:
            return {"error": "索引不存在"}
        target = actor_output_dir(d, outdir=(outdir or "").strip() or VIDEOS_ROOT)
        if os.path.isdir(target):
            os.startfile(target)
            return {"ok": True}
        return {"error": "演员目录尚未创建（开始下载后自动创建）: " + target}

    # ------------------------------------------------------------------
    # 站点规则 & 历史记录
    # ------------------------------------------------------------------
    def list_sites(self):
        return [
            {
                "site": r.get("site", ""),
                "adapter": r.get("adapter", "generic"),
                "domain": r.get("domain", ""),
                "note": r.get("note", ""),
            }
            for r in load_rules()
        ]

    def open_sites_file(self):
        p = os.path.join(HERE, "sites.json")
        if os.path.exists(p):
            os.startfile(p)
            return {"ok": True}
        return {"error": "未找到 sites.json"}

    def _load_history(self):
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return []

    def _save_history(self, url, ok, skip, fail):
        self.history.insert(0, {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "url": url, "ok": ok, "skip": skip, "fail": fail,
        })
        self.history = self.history[:100]
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self.history, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def list_history(self):
        return list(self.history)

    def clear_history(self):
        self.history = []
        try:
            if os.path.exists(HISTORY_FILE):
                os.remove(HISTORY_FILE)
        except Exception:
            pass
        return True


def _pid_alive(pid):
    """判断 PID 对应的进程是否仍在运行：tasklist 最可靠（打包版 OpenProcess 权限受限）。"""
    try:
        import subprocess
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % int(pid), "/NH"],
            capture_output=True, text=True, timeout=5,
        ).stdout or ""
        return str(pid) in out
    except Exception:
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x100000 | 0x1000, False, int(pid))
            if h:
                k32.CloseHandle(h)
                return True
        except Exception:
            pass
        return True  # 判断不了时保守认为存活，避免误删正在用的锁


def _acquire_single_instance():
    """锁文件 + PID 探测：只允许一个下载器实例，杜绝双开写同一索引文件。

    锁文件放在程序目录，记录持有者 PID。进程异常退出后 PID 失效，锁自动作废。
    """
    lock_path = os.path.join(HERE, ".downloader.lock")
    try:
        if os.path.exists(lock_path):
            try:
                old_pid = int(open(lock_path, encoding="utf-8").read().strip())
            except Exception:
                old_pid = 0
            if old_pid and old_pid != os.getpid() and _pid_alive(old_pid):
                return None  # 已有实例在跑
        # 写入当前 PID 占用锁
        with open(lock_path, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        return lock_path
    except Exception:
        return "unsupported"  # 无法写锁时跳过限制


def _release_single_instance():
    try:
        lock_path = os.path.join(HERE, ".downloader.lock")
        if os.path.exists(lock_path):
            os.remove(lock_path)
    except Exception:
        pass


def main():
    _mutex = _acquire_single_instance()
    if _mutex is None:
        try:
            import ctypes
            # 3 秒后自动关闭的提示，避免第二个实例因模态框长期残留
            box = getattr(ctypes.windll.user32, "MessageBoxTimeoutW", None)
            if box:
                box(0, "下载器已经在运行，请勿重复打开。\n本窗口 3 秒后自动关闭。",
                    "通用视频下载器", 0x40, 0, 3000)
        except Exception:
            pass
        return  # 不弹窗、不驻留，直接退出

    api = BackendAPI()
    html_path = _resource_path("web_ui.html")
    with open(html_path, encoding="utf-8") as f:
        html_content = f.read()

    eff = api._effective_theme()
    bg = "#07090f" if eff == "dark" else "#edf1f8"
    window = webview.create_window(
        WINDOW_TITLE,
        html=html_content,
        js_api=api,
        width=1360,
        height=860,
        min_size=(1060, 700),
        background_color=bg,
    )
    api.attach_window(window)

    def on_shown():
        _apply_win_titlebar_by_title(WINDOW_TITLE, dark=(api._effective_theme() == "dark"))

    def on_closing():
        """关闭窗口时取消后台任务并确保进程真正退出。

        pywebview(edgechromium) 关闭窗口后 start() 有时不返回，加上 cf_bypass 的
        后台 worker 线程会让进程残留。这里取消任务 + 延迟强制退出，杜绝僵尸进程。
        """
        try:
            api.dl_cancel.set()
            api.idx_cancel.set()
        except Exception:
            pass
        try:
            import cf_bypass
            cf_bypass.abort()
            cf_bypass.close_browser()
        except Exception:
            pass
        _release_single_instance()
        # 给 WebView 一点时间自行清理，然后无条件强制退出进程
        threading.Timer(0.4, lambda: os._exit(0)).start()

    window.events.shown += on_shown
    window.events.closing += on_closing
    webview.start(gui="edgechromium")

    _release_single_instance()
    # start() 正常返回也兜底退出（防止非 daemon 线程/WebView 子进程残留）
    os._exit(0)


if __name__ == "__main__":
    main()
