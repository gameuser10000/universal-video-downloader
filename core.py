#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一调度层：网址 -> 匹配站点 -> 解析条目 -> 下载落盘。CLI 与 GUI 共用。"""
import os
import re
import sys
from urllib.parse import urlparse

from engine import VIDEOS_ROOT, safe_name, log, download_m3u8, download_direct, already_done, Client, ensure_disk_space
from registry import match_site, classify, normalize_url, detect_adapter_by_html
from extractors import resolve, _text


def match_site_smart(url, logfn=log, probe=True):
    """先按内置/sites.json 规则匹配；未命中时抓页面做特征指纹，动态生成适配器规则。

    返回 (rule, url, detected) —— detected 为 (adapter, confidence, reason)，
    命中内置规则时 detected 为 None。
    """
    rule, u = match_site(url)
    if rule.get("adapter") != "generic" or not probe:
        return rule, u, None
    # 直链无需探测
    if re.search(r"\.(m3u8|mp4|mkv|webm|ts)(?:\?|$)", u, re.I):
        return rule, u, None
    host = (urlparse(u).hostname or "")
    if not host:
        return rule, u, None
    try:
        client = Client(referer="https://%s/" % host, origin="https://%s" % host, retries=1)
        r = client.get(u)
        html = _text(r)
    except Exception as e:
        logfn("  [自动识别] 页面读取失败，使用通用适配器: %s" % str(e)[:60])
        return rule, u, None
    adapter, confidence, reason = detect_adapter_by_html(html, u)
    if adapter == "generic" or confidence < 2:
        logfn("  [自动识别] %s" % reason)
        return rule, u, (adapter, confidence, reason)
    detected = (adapter, confidence, reason)
    rule = {
        "site": host,
        "domain": re.escape(host),
        "adapter": adapter,
        "referer": "https://%s/" % host,
        "origin": "https://%s" % host,
        "cdns": [],
        "note": "自动识别: %s" % reason,
        "patterns": {},
    }
    logfn("  [自动识别] %s -> 适配器 %s (置信度 %d): %s" % (host, adapter, confidence, reason))
    return rule, u, detected


def out_path(item, outdir=None, mode="site"):
    site = item.get("site") or "other"
    title = safe_name(item.get("title") or "video")
    date = item.get("date", "")
    prefix = (date + "_") if re.match(r"^(19|20)\d{2}-\d{2}-\d{2}$", date) else ""
    name = prefix + title + ".mp4"
    if mode == "flat":
        base = outdir or VIDEOS_ROOT
    elif mode == "site":
        base = os.path.join(outdir or VIDEOS_ROOT, site)
    else:  # site/author
        base = os.path.join(outdir or VIDEOS_ROOT, site, safe_name(item.get("author") or "", 40))
    path = os.path.join(base, name)
    # 当前盘空间不足时自动换到有空间的盘（保持目录结构）
    path, _switched = ensure_disk_space(path, logfn=log)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def download_item(item, rule, outdir=None, seg_workers=32, quality="low", logfn=log, skip_existing=True):
    path = out_path(item, outdir)
    if skip_existing and already_done(path):
        logfn("  跳过已存在: %s" % os.path.basename(path))
        return "skip", path
    url = item.get("media_url", "")
    if not url:
        return "fail", path
    path_holder = {"v": path}
    def _on_change(new_path):
        path_holder["v"] = new_path
        item["local_path"] = new_path
    if ".m3u8" in url.lower():
        ok = download_m3u8(url, path, cdns=rule.get("cdns", []), workers=seg_workers,
                           quality=quality, referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                           on_path_change=_on_change)
    else:
        ok = download_direct(url, path, referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                             on_path_change=_on_change)
    return ("ok" if ok else "fail"), path_holder["v"]


def run(url, pages=1, seg_workers=32, quality="low", outdir=None, probe=False, logfn=log, eventfn=None,
        browser=None):
    """返回 (rule, items, results)。results: [(status, path)]

    browser: None 沿用全局配置；"auto" 被拦截时才启用；"force" 全部走浏览器；
             "off" 关闭浏览器绕过。


    eventfn 可选，用于 GUI 实时更新，收到结构化事件元组：
      ("match", site, adapter, kind, note)
      ("items", items)
      ("progress", index, total, title, status, path)
      ("done", ok, skip, fail)
    """
    def ev(*args):
        if eventfn:
            try:
                eventfn(*args)
            except Exception:
                pass

    if browser is not None:
        try:
            import cf_bypass
            cf_bypass.configure(mode=browser)
            logfn("浏览器绕过: %s" % browser)
        except Exception:
            pass

    rule, url, _detected = match_site_smart(url, logfn=logfn)
    kind = classify(url, rule)
    logfn("网址: %s" % url)
    logfn("匹配站点: %s  |  适配器: %s  |  类型: %s" %
          (rule["site"], rule.get("adapter", "generic"), kind))
    if rule.get("note"):
        logfn("提示: %s" % rule["note"])
    ev("match", rule["site"], rule.get("adapter", "generic"), kind, rule.get("note", ""))
    items = resolve(url, rule, pages=pages, logfn=logfn, quality=quality)
    logfn("解析到 %d 个视频" % len(items))
    ev("items", items)
    if probe:
        for it in items[:20]:
            logfn("  [探测] %s | %s" % (it.get("title", "")[:40], it.get("media_url", "")[:90]))
        ev("done", 0, 0, 0)
        return rule, items, []
    results = []
    for i, it in enumerate(items, 1):
        logfn("[%d/%d] %s" % (i, len(items), it.get("title", "")[:50]))
        st, path = download_item(it, rule, outdir=outdir, seg_workers=seg_workers,
                                 quality=quality, logfn=logfn)
        results.append((st, path))
        logfn("  %s -> %s" % (st.upper(), path))
        ev("progress", i, len(items), it.get("title", ""), st, path)
    ok = sum(1 for s, _ in results if s == "ok")
    skip = sum(1 for s, _ in results if s == "skip")
    fail = sum(1 for s, _ in results if s == "fail")
    logfn("完成: 成功 %d | 跳过 %d | 失败 %d" % (ok, skip, fail))
    ev("done", ok, skip, fail)
    return rule, items, results
