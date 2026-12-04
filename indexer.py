#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演员视频索引库：自动翻页建库、增量更新、持久化管理、一键下载全部视频。"""
import os
import re
import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import urlparse, unquote

from core import out_path, match_site_smart
from engine import (
    VIDEOS_ROOT, app_dir, safe_name, log,
    already_done, download_m3u8, download_direct,
)
from registry import match_site, normalize_url
from extractors import collect_listing_items, resolve_single, fetch_item_date, _year_from_title

# 索引文件写锁：预热/下载/建库可能并发写同一批文件，串行化避免内容互相覆盖
_INDEX_WRITE_LOCK = threading.RLock()


def index_dir():
    d = os.path.join(app_dir(), "indexes")
    os.makedirs(d, exist_ok=True)
    return d


def _index_path(index_id):
    return os.path.join(index_dir(), safe_name(index_id, 90) + ".json")


def _guess_actor_name(url, page_title=""):
    if page_title:
        t = re.sub(r"\s*[-|_·].*$", "", page_title).strip()
        if t and len(t) <= 40:
            return t
    parts = [unquote(p) for p in urlparse(url).path.split("/") if p]
    for marker in ("actresses", "models", "model", "actor", "star", "tag"):
        if marker in [p.lower() for p in parts]:
            idx = [p.lower() for p in parts].index(marker)
            if idx + 1 < len(parts):
                return parts[idx + 1]
    return parts[-1] if parts else "actor"


def item_year(item):
    """获取视频条目的 4 位年份（优先 year -> date[:4] -> 标题合理年份）。"""
    y = str(item.get("year") or "").strip()
    if len(y) == 4 and y.isdigit():
        return y
    d = str(item.get("date") or "").strip()
    if len(d) >= 4 and d[:4].isdigit():
        return d[:4]
    return _year_from_title(item.get("title", ""))


def item_matches_year(item, year_filter):
    if not year_filter or year_filter in ("all", "全部", "全部年份"):
        return True
    y = item_year(item)
    if year_filter in ("unknown", "未知年份"):
        return not y
    return y == str(year_filter)


def index_years(data):
    """统计索引中各年份视频数量，返回 ([(year, count), ...], unknown_count)。"""
    counts = {}
    unknown = 0
    for it in data.get("items", []):
        y = item_year(it)
        if y:
            counts[y] = counts.get(y, 0) + 1
        else:
            unknown += 1
    years = sorted(counts.items(), key=lambda kv: kv[0], reverse=True)
    return years, unknown


def index_stats(data, year_filter=None):
    items = [x for x in data.get("items", []) if item_matches_year(x, year_filter)]
    total = len(items)
    ok = sum(1 for x in items if x.get("status") == "ok")
    skip = sum(1 for x in items if x.get("status") == "skip")
    fail = sum(1 for x in items if x.get("status") == "fail")
    done = ok + skip
    pending = total - done - fail
    return {"total": total, "done": done, "ok": ok, "skip": skip, "fail": fail, "pending": pending}


def load_index(index_id):
    p = _index_path(index_id)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_index(data):
    p = _index_path(data["id"])
    with _INDEX_WRITE_LOCK:
        _save_index_unlocked(data, p)


def _save_index_unlocked(data, p=None):
    """实际写盘（调用方需持有 _INDEX_WRITE_LOCK）。"""
    p = p or _index_path(data["id"])
    # 唯一 tmp 名：避免多进程/多线程同时写同一 .tmp 互相覆盖（WinError 5）
    tmp = "%s.%d.%d.tmp" % (p, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    # 跨进程替换加短重试，Windows 上目标被占用时等待释放
    last = None
    for _ in range(6):
        try:
            os.replace(tmp, p)
            return p
        except OSError as e:
            last = e
            time.sleep(0.15)
    try:
        os.remove(tmp)
    except Exception:
        pass
    raise last


def delete_index(index_id):
    p = _index_path(index_id)
    if os.path.isfile(p):
        os.remove(p)
        return True
    return False


def list_indexes():
    """列出全部已建演员索引，按最近更新时间倒序。"""
    d = index_dir()
    out = []
    for name in os.listdir(d):
        if not name.endswith(".json"):
            continue
        p = os.path.join(d, name)
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("id"):
                out.append(data)
        except Exception:
            continue
    out.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return out


def build_or_update_index(source_url, actor_name="", max_pages=0,
                          logfn=log, cancel_event=None, progress_fn=None, rebuild=False):
    """抓全某演员主页/搜索页的所有视频，新建或更新本地索引库。

    rebuild=False（增量）：往旧库补新条目，适合"更新/全部更新"。
    rebuild=True（重建）：用本次抓到的完整列表替换旧 items，按 page_url 继承
        已下载状态/日期/媒体地址；适合"重新建索引"——旧库是半截时不会被卡住。
    返回 (index_data, added_count)。
    """
    rule, norm_url, _detected = match_site_smart(source_url, logfn=logfn)
    logfn("建立索引: %s (站点=%s, 适配器=%s, 最大页数=%s)" % (
        norm_url, rule["site"], rule.get("adapter", "generic"),
        "全部" if not max_pages else str(max_pages),
    ))
    page_title, fetched = collect_listing_items(
        norm_url, rule, max_pages=max_pages,
        logfn=logfn, cancel_event=cancel_event, progress_fn=progress_fn,
    )
    actor = (actor_name or "").strip() or _guess_actor_name(norm_url, page_title)
    index_id = safe_name("%s_%s" % (rule["site"], actor), 80)

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    existing = load_index(index_id)
    # 旧库按 URL 索引，用于继承下载状态 / 补全字段
    old_by_url = ({it["page_url"]: it for it in existing.get("items", []) if it.get("page_url")}
                  if existing else {})
    created_at = existing.get("created_at", now) if existing else now

    # rebuild 模式：以本次抓取的完整列表为基底（旧库是半截时不会被卡住）
    items = [] if rebuild else list(existing.get("items", [])) if existing else []
    added = 0
    for it in fetched:
        pu = it.get("page_url", "")
        if not pu:
            continue
        old = old_by_url.get(pu)
        if rebuild:
            # 新建条目，继承旧的下载进度与已补全信息
            entry = {
                "title": it.get("title") or "video",
                "page_url": pu,
                "media_url": it.get("media_url", "") or (old.get("media_url", "") if old else ""),
                "date": it.get("date", "") or (old.get("date", "") if old else ""),
                "year": it.get("year") or item_year(it) or (old.get("year", "") if old else ""),
                "site": rule["site"],
                "author": actor,
                "status": old.get("status", "pending") if old else "pending",
                "local_path": old.get("local_path", "") if old else "",
            }
            for k in ("media_quality", "quality_label"):
                if old and old.get(k):
                    entry[k] = old[k]
            items.append(entry)
            if not old:
                added += 1
            continue
        # 增量模式：已存在则只补全缺失字段
        if old:
            if not old.get("date") and it.get("date"):
                old["date"] = it["date"]
            if not old.get("year") and it.get("year"):
                old["year"] = it["year"]
            continue
        entry = {
            "title": it.get("title") or "video",
            "page_url": pu,
            "media_url": it.get("media_url", ""),
            "date": it.get("date", ""),
            "year": it.get("year") or item_year(it),
            "site": rule["site"],
            "author": actor,
            "status": "pending",
            "local_path": "",
        }
        items.append(entry)
        added += 1

    data = {
        "id": index_id,
        "actor": actor,
        "site": rule["site"],
        "adapter": rule.get("adapter", "generic"),
        "source_url": norm_url,
        "created_at": created_at,
        "updated_at": now,
        "items": items,
    }
    save_index(data)
    logfn("索引完成 [%s]: 共 %d 部视频（本次新增 %d 部）" % (actor, len(items), added))
    return data, added


def import_urls_to_index(actor_name, urls, logfn=log):
    """手动将一批视频链接导入到指定演员的索引库中。"""
    clean_urls = [normalize_url(u) for u in urls if (u or "").strip()]
    if not clean_urls:
        raise ValueError("没有有效的网址")
    rule, _ = match_site(clean_urls[0])
    actor = (actor_name or "").strip() or "未命名演员"
    index_id = safe_name("%s_%s" % (rule["site"], actor), 80)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    existing = load_index(index_id)
    items = list(existing.get("items", [])) if existing else []
    by_url = {it["page_url"]: it for it in items if it.get("page_url")}
    created_at = existing.get("created_at", now) if existing else now

    added = 0
    for u in clean_urls:
        if u in by_url:
            continue
        is_direct = bool(re.search(r"\.(m3u8|mp4|mkv|webm|ts)(?:\?|$)", u, re.I))
        title = unquote(urlparse(u).path.rstrip("/").split("/")[-1]) or "video"
        entry = {
            "title": title[:120],
            "page_url": u,
            "media_url": u if is_direct else "",
            "date": "",
            "site": rule["site"],
            "author": actor,
            "status": "pending",
            "local_path": "",
        }
        items.append(entry)
        by_url[u] = entry
        added += 1

    data = {
        "id": index_id,
        "actor": actor,
        "site": rule["site"],
        "adapter": rule.get("adapter", "generic"),
        "source_url": existing.get("source_url", clean_urls[0]) if existing else clean_urls[0],
        "created_at": created_at,
        "updated_at": now,
        "items": items,
    }
    save_index(data)
    logfn("已导入 %d 条链接到演员索引 [%s]（总计 %d 部）" % (added, actor, len(items)))
    return data, added


def actor_output_dir(data, outdir=None):
    base = outdir or VIDEOS_ROOT
    return os.path.join(base, data.get("site") or "other", safe_name(data.get("actor") or "actor", 40))


def download_index(index_id, outdir=None, seg_workers=32, quality="low",
                   only_failed=False, year_filter=None, logfn=log, cancel_event=None, eventfn=None):
    """一键下载某个演员索引库中的全部（或按年份筛选/失败）视频，自动跳过已完成并持久化进度。"""
    data = load_index(index_id)
    if not data:
        raise ValueError("索引不存在: " + str(index_id))

    actor = data.get("actor", "actor")
    items = data.get("items", [])
    if not items:
        logfn("[%s] 索引为空，无需下载" % actor)
        return 0, 0, 0

    rule, _ = match_site(data.get("source_url") or items[0].get("page_url", ""))
    targets = []
    for idx, it in enumerate(items):
        if not item_matches_year(it, year_filter):
            continue
        st = it.get("status", "pending")
        if only_failed:
            if st == "fail":
                targets.append((idx, it))
        else:
            if st not in ("ok", "skip"):
                targets.append((idx, it))

    total = len(targets)
    y_desc = (" [%s年]" % year_filter) if (year_filter and year_filter not in ("all", "unknown")) else (
        " [未知年份]" if year_filter == "unknown" else ""
    )
    if total == 0:
        logfn("[%s]%s 没有待下载的视频" % (actor, y_desc))
        if eventfn:
            eventfn("index_done", index_id, 0, 0, 0)
        return 0, 0, 0

    logfn("开始批量下载演员 [%s]%s：待处理 %d / 总计 %d 部" % (actor, y_desc, total, len(items)))
    ok = skip = fail = 0

    for step, (item_idx, it) in enumerate(targets, 1):
        if cancel_event and cancel_event.is_set():
            logfn("[停止] 已暂停演员 [%s] 批量下载，已完成进度已保存" % actor)
            break

        it["author"] = actor
        it["site"] = data.get("site") or it.get("site") or rule["site"]
        path = out_path(it, outdir=outdir, mode="author")

        if already_done(path):
            it["status"] = "skip"
            it["local_path"] = path
            skip += 1
            logfn("[%d/%d] 跳过已存在: %s" % (step, total, os.path.basename(path)))
        else:
            media_url = it.get("media_url", "")
            cached_q = it.get("media_quality", "")
            if not media_url or (cached_q and cached_q != quality) or (not cached_q and ".m3u8" not in media_url.lower()):
                logfn("[%d/%d] 解析详情页 (%s): %s" % (step, total, quality, it.get("title", "")[:50]))
                try:
                    resolved = resolve_single(it["page_url"], rule, logfn=logfn, quality=quality)
                except Exception as ex:
                    logfn("  解析异常: %s" % str(ex)[:100])
                    resolved = None
                if resolved and resolved.get("media_url"):
                    media_url = resolved["media_url"]
                    it["media_url"] = media_url
                    it["media_quality"] = quality
                    if resolved.get("quality_label"):
                        it["quality_label"] = resolved["quality_label"]
                    if resolved.get("title") and (not it.get("title") or it["title"] == "video"):
                        it["title"] = resolved["title"]
                    if resolved.get("date"):
                        it["date"] = resolved["date"]
                        # 真实日期优先于插值/相对时间猜的 year（避免 2026 视频被标成 2021）
                        if resolved["date"][:4].isdigit():
                            it["year"] = resolved["date"][:4]
                    path = out_path(it, outdir=outdir, mode="author")

            if not media_url:
                it["status"] = "fail"
                fail += 1
                logfn("  FAIL -> 未解析到媒体地址")
            else:
                qlbl = it.get("quality_label") or quality
                logfn("[%d/%d] 下载中 [%s]: %s" % (step, total, qlbl, it.get("title", "")[:50]))
                path_holder = {"v": path}
                def _on_path_change(new_path, _h=path_holder, _it=it):
                    _h["v"] = new_path
                    _it["local_path"] = new_path
                if ".m3u8" in media_url.lower():
                    res = download_m3u8(
                        media_url, path, cdns=rule.get("cdns", []),
                        workers=seg_workers, quality=quality,
                        referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                        on_path_change=_on_path_change,
                    )
                else:
                    res = download_direct(
                        media_url, path,
                        referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                        logfn=logfn, on_path_change=_on_path_change,
                    )
                path = path_holder["v"]  # 换盘后使用最终路径
                if res:
                    it["status"] = "ok"
                    it["local_path"] = path
                    ok += 1
                    logfn("  OK -> %s" % path)
                else:
                    it["status"] = "fail"
                    fail += 1
                    logfn("  FAIL -> %s" % it.get("title", "")[:50])

        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_index(data)
        if eventfn:
            eventfn("index_progress", index_id, step, total, item_idx, dict(it), ok, skip, fail)

    logfn("演员 [%s] 批量下载结束: 成功 %d | 跳过 %d | 失败 %d" % (actor, ok, skip, fail))
    if eventfn:
        eventfn("index_done", index_id, ok, skip, fail)
    return ok, skip, fail


def _date_to_float(date_str, year_str):
    """把 YYYY-MM-DD 转成浮点年份（如 2024-07-01 -> 2024.5），用于日期插值预测。"""
    if date_str and len(date_str) >= 10:
        try:
            y = int(date_str[:4])
            m = int(date_str[5:7])
            d = int(date_str[8:10])
            return y + ((m - 1) * 30.4 + (d - 1)) / 365.25
        except Exception:
            pass
    if year_str and str(year_str).isdigit():
        return int(year_str) + 0.5
    return 0.0


def _interp_split(lo, hi, yl, yh, tsl, tsh):
    """根据两端精确日期预测年份边界位置，受保护区间限制防止极端退化。"""
    span = hi - lo
    if span <= 4 or not tsl or not tsh or abs(tsl - tsh) < 0.01:
        return (lo + hi) // 2
    yl_i, yh_i = int(yl), int(yh)
    # 目标边界：紧邻两端的整年分界线（如 2025 vs 2024 -> 目标 2025.0）
    if yl_i > yh_i:
        target = float((yl_i + yh_i + 1) // 2)
    else:
        target = float((yl_i + yh_i + 1) // 2)
    ratio = (tsl - target) / (tsl - tsh)
    # 限制在 [0.15, 0.85] 内，兼顾插值速度与最坏情况 O(log N) 保证
    ratio = max(0.15, min(0.85, ratio))
    guess = lo + int(round(span * ratio))
    return max(lo + 1, min(hi - 1, guess))


def fill_index_dates(index_id, logfn=log, cancel_event=None, eventfn=None, max_workers=6):
    """使用【并发多路分治 + 日期插值预测】为按时间排序的索引极速标注全部视频年份。"""
    data = load_index(index_id)
    if not data:
        raise ValueError("索引不存在: " + str(index_id))
    actor = data.get("actor", "actor")
    items = data.get("items", [])

    # 存量修复：有真实完整日期的条目，year 必须以日期为准（修掉插值把 2026 标成 2021 的旧数据）
    repaired = 0
    for it in items:
        d = str(it.get("date") or "")
        if len(d) >= 10 and d[:4].isdigit() and str(it.get("year")) != d[:4]:
            it["year"] = d[:4]
            repaired += 1
    if repaired:
        logfn("  [年份校正] 依据真实日期修正 %d 条年份" % repaired)
        save_index(data)

    n = len(items)
    if n == 0:
        if eventfn:
            eventfn("index_dates_done", index_id, 0, 0)
        return 0, 0

    def stored_year(it):
        y = str(it.get("year") or "").strip()
        if len(y) == 4 and y.isdigit():
            return y
        d = str(it.get("date") or "").strip()
        if len(d) >= 4 and d[:4].isdigit():
            return d[:4]
        return ""

    missing_total = sum(1 for it in items if not stored_year(it))
    if missing_total == 0:
        logfn("[%s] 所有视频均已有年份信息" % actor)
        if eventfn:
            eventfn("index_dates_done", index_id, 0, 0)
        return 0, 0

    rule, _ = match_site(data.get("source_url") or items[0].get("page_url", ""))
    lock = threading.Lock()
    cache = {}  # idx -> (year_str, float_ts)
    stats = {"probes": 0, "tagged": 0, "waves": 0}

    def notify(done=False):
        if not eventfn:
            return
        if done:
            eventfn("index_dates_done", index_id, stats["tagged"], n)
        else:
            eventfn("index_dates_progress", index_id, stats["tagged"], n, stats["probes"])

    def probe_one(idx):
        with lock:
            if idx in cache:
                return idx, cache[idx]
            existing_y = stored_year(items[idx])
            if existing_y:
                ts = _date_to_float(items[idx].get("date", ""), existing_y)
                cache[idx] = (existing_y, ts)
                return idx, cache[idx]
        if cancel_event and cancel_event.is_set():
            return idx, ("", 0.0)
        with lock:
            stats["probes"] += 1
        d, y = "", ""
        try:
            d, y = fetch_item_date(items[idx]["page_url"], rule)
        except Exception as ex:
            logfn("  [并发插值标年份] #%d 探测失败: %s" % (idx + 1, str(ex)[:60]))
        ts = _date_to_float(d, y)
        with lock:
            had_y = bool(stored_year(items[idx]))
            if d:
                items[idx]["date"] = d
            if y:
                items[idx]["year"] = y
                if not had_y:
                    stats["tagged"] += 1
            cache[idx] = (y, ts)
        return idx, (y, ts)

    def probe_batch(indices):
        uniq = []
        seen = set()
        for i in indices:
            if 0 <= i < n and i not in seen:
                seen.add(i)
                uniq.append(i)
        if not uniq:
            return {}
        stats["waves"] += 1
        w = max(1, min(max_workers, len(uniq)))
        out = {}
        with ThreadPoolExecutor(max_workers=w) as ex:
            futs = [ex.submit(probe_one, i) for i in uniq]
            for fut in as_completed(futs):
                i, val = fut.result()
                out[i] = val
        return out

    def fill_range(lo, hi, year_str):
        changed = 0
        for i in range(lo, hi + 1):
            if not stored_year(items[i]):
                items[i]["year"] = year_str
                stats["tagged"] += 1
                changed += 1
        return changed

    # 数量很少时直接一轮并发查完
    if n <= 16:
        logfn("开始并发补全 [%s] 年份（共 %d 部）" % (actor, n))
        probe_batch(list(range(n)))
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_index(data)
        logfn("年份补全结束 [%s]：查询 %d 次，标注 %d / %d 部" % (actor, stats["probes"], stats["tagged"], n))
        notify(True)
        return stats["tagged"], n

    logfn("开始并发插值分治标年份 [%s]（总计 %d 部，并发=%d）" % (actor, n, max_workers))

    # 第 0 轮：并发查首尾 + 少量等分点，直接一轮铺开全局！
    init_probes = [0, n - 1]
    if n > max_workers * 2:
        step = n / (max_workers + 1)
        for k in range(1, max_workers + 1):
            init_probes.append(int(round(step * k)))
    res0 = probe_batch(init_probes)

    # 找有效首尾端点
    lo_idx, y_lo, ts_lo = 0, res0.get(0, ("", 0.0))[0], res0.get(0, ("", 0.0))[1]
    if not y_lo:
        for i in range(1, min(5, n)):
            _, (y_lo, ts_lo) = probe_one(i)
            if y_lo:
                lo_idx = i
                break
    hi_idx, y_hi, ts_hi = n - 1, res0.get(n - 1, ("", 0.0))[0], res0.get(n - 1, ("", 0.0))[1]
    if not y_hi:
        for i in range(n - 2, max(-1, n - 6), -1):
            _, (y_hi, ts_hi) = probe_one(i)
            if y_hi:
                hi_idx = i
                break

    if not y_lo or not y_hi:
        logfn("  [并发插值标年份] 首尾无法读取发行年份（可能站点返回 403/无日期），已停止")
        notify(True)
        return stats["tagged"], n

    if lo_idx > 0:
        fill_range(0, lo_idx, y_lo)
    if hi_idx < n - 1:
        fill_range(hi_idx, n - 1, y_hi)

    # 收集第 0 轮所有落入合理单调区间的锚点，直接切出初始子区间
    g_lo, g_hi = min(y_lo, y_hi), max(y_lo, y_hi)
    anchors = [(lo_idx, y_lo, ts_lo)]
    for idx in sorted(res0.keys()):
        if lo_idx < idx < hi_idx:
            y, ts = res0[idx]
            if y and g_lo <= y <= g_hi:
                # 保证单调方向一致，过滤偶发乱序点
                prev_y = anchors[-1][1]
                if (y_lo >= y_hi and y <= prev_y) or (y_lo <= y_hi and y >= prev_y):
                    anchors.append((idx, y, ts))
    anchors.append((hi_idx, y_hi, ts_hi))

    intervals = []
    for a, b in zip(anchors, anchors[1:]):
        if a[1] == b[1]:
            fill_range(a[0], b[0], a[1])
        elif b[0] - a[0] > 1:
            intervals.append((a[0], b[0], a[1], b[1], a[2], b[2]))

    data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_index(data)
    notify(False)

    # 波次并发分治循环
    while intervals and not (cancel_event and cancel_event.is_set()):
        # 为本轮每个区间分配探针（若区间数少于并发数，给宽区间分配多个探针）
        plan = []  # [(interval, [probe_indices])]
        all_probes = []
        extra_budget = max(0, max_workers - len(intervals))
        # 按区间宽度降序，优先把多余并发预算分给最宽的区间
        order = sorted(range(len(intervals)), key=lambda i: intervals[i][1] - intervals[i][0], reverse=True)
        alloc = {i: 1 for i in range(len(intervals))}
        for idx_i in order:
            if extra_budget <= 0:
                break
            span = intervals[idx_i][1] - intervals[idx_i][0]
            if span > 12:
                add_k = min(extra_budget, 2 if span > 40 else 1)
                alloc[idx_i] += add_k
                extra_budget -= add_k

        for idx_i, iv in enumerate(intervals):
            lo, hi, yl, yh, tsl, tsh = iv
            k = alloc[idx_i]
            pts = []
            if k == 1:
                pts.append(_interp_split(lo, hi, yl, yh, tsl, tsh))
            else:
                step = (hi - lo) / (k + 1)
                for j in range(1, k + 1):
                    p = int(round(lo + step * j))
                    if lo < p < hi and p not in pts:
                        pts.append(p)
            plan.append((iv, pts))
            all_probes.extend(pts)

        res = probe_batch(all_probes)
        next_intervals = []
        for iv, pts in plan:
            lo, hi, yl, yh, tsl, tsh = iv
            lo_b, hi_b = min(yl, yh), max(yl, yh)
            chain = [(lo, yl, tsl)]
            for p in sorted(pts):
                y, ts = res.get(p, ("", 0.0))
                if not y or not (lo_b <= y <= hi_b):
                    continue
                prev_y = chain[-1][1]
                if (yl >= yh and y <= prev_y) or (yl <= yh and y >= prev_y):
                    chain.append((p, y, ts))
            chain.append((hi, yh, tsh))

            if len(chain) == 2:
                # 探针全部无效或乱序：退回严格中点防止死循环
                mid = (lo + hi) // 2
                if mid not in pts and lo < mid < hi:
                    next_intervals.append((lo, hi, yl, yh, 0.0, 0.0))
                continue

            for a, b in zip(chain, chain[1:]):
                if a[1] == b[1]:
                    fill_range(a[0], b[0], a[1])
                elif b[0] - a[0] > 1:
                    next_intervals.append((a[0], b[0], a[1], b[1], a[2], b[2]))

        intervals = next_intervals
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_index(data)
        notify(False)

    logfn("并发插值标年份完成 [%s]：仅 %d 轮并发 / %d 个详情页，共标注 %d / %d 部" % (
        actor, stats["waves"], stats["probes"], stats["tagged"], n
    ))
    notify(True)
    return stats["tagged"], n


def fill_all_index_dates(max_workers=3, logfn=log, cancel_event=None, eventfn=None):
    """并发为所有存在缺失年份的演员索引执行二分法年份补全。"""
    targets = []
    for d in list_indexes():
        if any(not item_year(it) for it in d.get("items", [])):
            targets.append((d["id"], d.get("actor", "")))
    total = len(targets)
    if total == 0:
        logfn("所有演员索引均已包含年份信息，无需补全")
        if eventfn:
            eventfn("index_dates_batch_done", 0, 0, 0)
        return 0, 0, 0

    workers = max(1, min(max_workers, total))
    logfn("开始并发补全 %d 位演员的缺失年份（并发数=%d）" % (total, workers))
    lock = threading.Lock()
    st = {"done": 0, "ok": 0, "fail": 0, "tagged": 0}

    def run_one(idx_id, actor_name):
        if cancel_event and cancel_event.is_set():
            return 0
        def sub_ev(*args):
            if args and args[0] == "index_dates_progress" and eventfn:
                _, _, tagged, tot, probes = args
                with lock:
                    d_cnt = st["done"]
                eventfn("index_dates_batch_progress", d_cnt, total, actor_name, tagged, tot, probes)
        tagged, _ = fill_index_dates(idx_id, logfn=logfn, cancel_event=cancel_event, eventfn=sub_ev)
        return tagged

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run_one, iid, name): (iid, name) for iid, name in targets}
        for fut in as_completed(futs):
            iid, name = futs[fut]
            try:
                tagged = fut.result()
                with lock:
                    st["done"] += 1
                    st["ok"] += 1
                    st["tagged"] += tagged
                    d_cnt = st["done"]
                if eventfn:
                    eventfn("index_dates_batch_item_done", iid, name, tagged, d_cnt, total)
            except Exception as ex_err:
                with lock:
                    st["done"] += 1
                    st["fail"] += 1
                logfn("[异常] 补全年份失败 (%s): %s" % (name, str(ex_err)[:120]))

    logfn("全部演员年份补全完成：成功 %d / 失败 %d 位（累计标注 %d 部）" % (
        st["ok"], st["fail"], st["tagged"]
    ))
    if eventfn:
        eventfn("index_dates_batch_done", st["ok"], st["fail"], st["tagged"])
    return st["ok"], st["fail"], st["tagged"]


def parse_actor_entries(raw_text, default_actor=""):
    """解析多行演员链接输入，支持每行一个 URL 或 '演员名 | URL' 格式。"""
    entries = []
    seen = set()
    lines = [x.strip() for x in (raw_text or "").splitlines() if x.strip()]
    for line in lines:
        actor = ""
        url = line
        if "|" in line:
            left, right = line.split("|", 1)
            if "http" in right.lower() or "." in right:
                actor, url = left.strip(), right.strip()
        elif "，" in line or "," in line:
            sep = "，" if "，" in line else ","
            left, right = line.split(sep, 1)
            if right.strip().lower().startswith(("http://", "https://")):
                actor, url = left.strip(), right.strip()
        url = normalize_url(url)
        if not url or url in seen:
            continue
        seen.add(url)
        entries.append((actor, url))
    if len(entries) == 1 and not entries[0][0] and (default_actor or "").strip():
        entries[0] = (default_actor.strip(), entries[0][1])
    return entries


def build_or_update_batch(entries, max_workers=3, logfn=log, cancel_event=None, eventfn=None, rebuild=True):
    """并发批量建立或增量更新多个演员的索引库。

    entries: [(actor_name, source_url), ...]
    返回 (ok_count, fail_count, total_added, last_index_id)。
    """
    total = len(entries)
    if total == 0:
        return 0, 0, 0, None

    workers = max(1, min(max_workers, total))
    logfn("开始并发索引 %d 位演员（并发数=%d）" % (total, workers))
    lock = threading.Lock()
    state = {"done": 0, "ok": 0, "fail": 0, "added": 0, "last_id": None}

    def run_one(actor_name, url):
        if cancel_event and cancel_event.is_set():
            return None
        label = actor_name or _guess_actor_name(url)

        def on_prog(pg, total_pg, cnt):
            if eventfn:
                with lock:
                    d = state["done"]
                eventfn("index_batch_progress", d, total, label, pg, total_pg, cnt)

        data, added = build_or_update_index(
            url, actor_name=actor_name, max_pages=0, rebuild=rebuild,
            logfn=logfn, cancel_event=cancel_event, progress_fn=on_prog,
        )
        return data, added

    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_map = {ex.submit(run_one, a, u): (a, u) for a, u in entries}
        for fut in as_completed(fut_map):
            a, u = fut_map[fut]
            try:
                res = fut.result()
                if res is None:
                    continue
                data, added = res
                with lock:
                    state["done"] += 1
                    state["ok"] += 1
                    state["added"] += added
                    state["last_id"] = data["id"]
                    d = state["done"]
                if eventfn:
                    eventfn("index_batch_item_done", data, added, d, total)
            except Exception as ex_err:
                with lock:
                    state["done"] += 1
                    state["fail"] += 1
                    d = state["done"]
                logfn("[异常] 演员索引失败 (%s): %s" % (a or u, str(ex_err)[:160]))
                if eventfn:
                    eventfn("index_batch_progress", d, total, a or u, 0, 0, 0)

    logfn("批量索引完成: 成功 %d / 失败 %d（累计新增 %d 部）" % (
        state["ok"], state["fail"], state["added"]
    ))
    if eventfn:
        eventfn("index_batch_done", state["ok"], state["fail"], state["added"], state["last_id"])
    return state["ok"], state["fail"], state["added"], state["last_id"]


def _patch_index_media(index_id, updates):
    """原子地把解析到的直链写回索引，只改 media 相关字段，不碰下载状态。

    updates: {page_url: {"media_url", "media_quality", "quality_label", "title", "date"}}
    """
    with _INDEX_WRITE_LOCK:
        data = load_index(index_id)
        if not data:
            return 0
        by_url = {it.get("page_url"): it for it in data.get("items", []) if it.get("page_url")}
        n = 0
        for pu, info in updates.items():
            it = by_url.get(pu)
            if not it:
                continue
            if info.get("media_url"):
                it["media_url"] = info["media_url"]
            if info.get("quality"):
                it["media_quality"] = info["quality"]
            if info.get("quality_label"):
                it["quality_label"] = info["quality_label"]
            if info.get("title") and (not it.get("title") or it["title"] == "video"):
                it["title"] = info["title"]
            if info.get("date"):
                it["date"] = info["date"]
                if len(info["date"]) >= 4 and info["date"][:4].isdigit():
                    it["year"] = info["date"][:4]  # 真实日期优先修正年份
            n += 1
        if n:
            data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            _save_index_unlocked(data)
        return n


def warm_index_media(index_id, quality="low", max_workers=4,
                     logfn=log, cancel_event=None, eventfn=None):
    """后台预热：并发解析索引中缺直链的 pending 条目，把 m3u8/mp4 直链缓存回索引。

    只解析不下载；已缓存且质量一致、已完成/失败的条目跳过。
    与下载并发时通过 _INDEX_WRITE_LOCK + 只改 media 字段避免互相覆盖。
    返回 (解析成功数, 失败数, 待处理总数)。
    """
    data = load_index(index_id)
    if not data:
        raise ValueError("索引不存在: " + str(index_id))
    actor = data.get("actor", "actor")
    items = data.get("items", [])
    rule, _ = match_site(data.get("source_url") or (items[0].get("page_url", "") if items else ""))

    targets = []
    for it in items:
        if it.get("status") not in ("pending", "fail"):
            continue
        if not it.get("page_url"):
            continue
        cached = it.get("media_quality", "")
        need = (not it.get("media_url")) or (cached and cached != quality) or \
               (not cached and ".m3u8" not in str(it.get("media_url", "")).lower())
        if need:
            targets.append(it)
    total = len(targets)
    if total == 0:
        logfn("[%s] 直链已全部缓存，无需预热" % actor)
        if eventfn:
            eventfn("index_warm_done", index_id, 0, 0, 0)
        return 0, 0, 0

    logfn("开始预热直链 [%s]：待解析 %d 部（并发=%d，质量=%s）" % (actor, total, max_workers, quality))
    w = max(1, min(max_workers, total))
    lock = threading.Lock()
    st = {"done": 0, "ok": 0, "fail": 0}
    pending_updates = {}

    def flush():
        if not pending_updates:
            return
        with lock:
            batch = dict(pending_updates)
            pending_updates.clear()
        try:
            _patch_index_media(index_id, batch)
        except Exception as e:
            logfn("  [预热] 写回索引失败: %s" % str(e)[:80])

    def resolve_one(it):
        if cancel_event and cancel_event.is_set():
            return
        pu = it["page_url"]
        info = {}
        try:
            resolved = resolve_single(pu, rule, logfn=lambda *_: None, quality=quality)
            if resolved and resolved.get("media_url"):
                info = {
                    "media_url": resolved["media_url"],
                    "quality": quality,
                    "quality_label": resolved.get("quality_label", ""),
                    "title": resolved.get("title", ""),
                    "date": resolved.get("date", ""),
                }
        except Exception:
            pass
        with lock:
            st["done"] += 1
            if info:
                st["ok"] += 1
                pending_updates[pu] = info
            else:
                st["fail"] += 1
            done = st["done"]
        if eventfn:
            eventfn("index_warm_progress", index_id, done, total, st["ok"], st["fail"])
        # 每 10 条写回一次，避免频繁落盘
        if done % 10 == 0:
            flush()

    with ThreadPoolExecutor(max_workers=w) as ex:
        futs = [ex.submit(resolve_one, it) for it in targets]
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception:
                pass
    flush()

    logfn("预热直链完成 [%s]：成功 %d / 失败 %d / 共 %d 部" % (
        actor, st["ok"], st["fail"], total
    ))
    if eventfn:
        eventfn("index_warm_done", index_id, st["ok"], st["fail"], total)
    return st["ok"], st["fail"], total
