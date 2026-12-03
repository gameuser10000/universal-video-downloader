#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""站点规则注册表 + URL 路由器。

粘贴任意网址 -> 归一化 -> 域名匹配内置规则 -> 选适配器 -> 判定网址类型。
用户可在 sites.json 里追加/覆盖规则，无需改代码。
"""
import os
import re
import sys
import json
from urllib.parse import urlparse, urljoin, unquote

HERE = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
        else os.path.dirname(os.path.abspath(__file__)))

# 内置规则：domain(正则) -> 适配器类型 + 该站点的请求参数
BUILTIN = [
    {
        "site": "missav", "domain": r"(?:^|\.)missav\d*\.(?:ws|ai|live|com|me|cc|tv)$",
        "adapter": "missav", "referer": "https://missav.ws/", "origin": "https://missav.ws",
        "cdns": ["surrit.com", "c.surrit.com", "b.surrit.com", "a.surrit.com"],
        "note": "有 Cloudflare 防护；直接 HTTP 请求可能返回 403",
        "patterns": {
            "actress": r"/(?:cn/)?actresses/[^/]+", "detail": r"/(?:cn/)?[a-z0-9-]{6,}",
            "search": r"/(?:cn/)?search", "genre": r"/(?:cn/)?genres/"
        }
    },
    {
        "site": "91md", "domain": r"(?:^|\.)91md\.(?:me|cc|tv|com)$",
        "adapter": "maccms", "referer": "http://91md.me/", "origin": "",
        "cdns": [], "api": "http://91md.me/api.php/vod/search.html?wd={kw}&page={page}",
        "note": "苹果CMS；API 搜索优先，HTTP 回退",
        "patterns": {"detail": r"/(?:index\.php/)?vod/(?:detail|play)/", "search": r"wd=|/vod/search"}
    },
    {
        "site": "cableav", "domain": r"(?:^|\.)cableav\.(?:video|com|net)$",
        "adapter": "wordpress", "referer": "https://cableav.video/", "origin": "",
        "cdns": [], "note": "WordPress / Vidorev",
        "patterns": {"detail": r"/info-\d+\.html", "search": r"/search", "list": r"/(?:page|search|tag|category)/"}
    },
    {
        "site": "porntrex", "domain": r"(?:^|\.)porntrex\.com$",
        "adapter": "kvs", "referer": "https://www.porntrex.com/", "origin": "",
        "cdns": [], "note": "KVS / mp4 直链",
        "patterns": {"detail": r"/video/", "model": r"/models/", "list": r"/(?:models|categories|tags|search)/"}
    },
]

GENERIC = {
    "site": "generic", "domain": r".*", "adapter": "generic",
    "referer": "", "origin": "", "cdns": [],
    "note": "通用兜底：从页面提取 m3u8/mp4（player_aaaa / video_url / <video> / 裸链）",
    "patterns": {"detail": r".*"}
}


def normalize_url(raw):
    raw = (raw or "").strip().strip('"\'')
    if not raw:
        return ""
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    return raw


def load_rules():
    rules = [dict(r) for r in BUILTIN]
    path = os.path.join(HERE, "sites.json")
    if os.path.exists(path):
        try:
            custom = json.load(open(path, encoding="utf-8-sig"))
            if isinstance(custom, dict):
                custom = custom.get("sites", [])
            for r in custom:
                if not isinstance(r, dict) or not r.get("domain"):
                    continue
                rules = [x for x in rules if x["domain"] != r["domain"]]
                rules.append(r)
        except Exception as e:
            print("[!] sites.json 读取失败: %s" % e)
    return rules


def match_site(url):
    u = normalize_url(url)
    if not u:
        return dict(GENERIC), u
    host = (urlparse(u).hostname or "").lower()
    for rule in load_rules():
        if re.search(rule["domain"], host, re.I):
            r = dict(rule)
            r.setdefault("patterns", {})
            r.setdefault("cdns", [])
            r.setdefault("note", "")
            r.setdefault("referer", "")
            r.setdefault("origin", "")
            return r, u
    return dict(GENERIC), u


def classify(url, rule):
    """判定网址类型：direct / detail / list / actress / model / search / unknown。"""
    u = normalize_url(url)
    path = urlparse(u).path.lower()
    if re.search(r"\.(m3u8|mp4|mkv|webm|ts)(?:\?|$)", u, re.I):
        return "direct"
    # 由规则自带 patterns 优先判定
    for kind in ("actress", "model", "detail", "search", "genre", "list"):
        pat = rule.get("patterns", {}).get(kind)
        if pat and re.search(pat, path + "?" + urlparse(u).query, re.I):
            return "actress" if kind == "genre" else kind
    # 通用启发式
    if re.search(r"/(?:page|list|category|tag|actor|actress|models|search)/", path):
        return "list"
    if re.search(r"/(?:video|vod|watch|detail|play|info)[-/]", path) or re.search(r"/\d+", path):
        return "detail"
    return "unknown"
