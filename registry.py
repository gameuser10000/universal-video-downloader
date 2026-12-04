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


def detect_adapter_by_html(html, url=""):
    """根据页面 HTML 特征自动识别站点程序类型（无内置规则时的兜底指纹）。

    返回 (adapter, confidence, reason)。confidence >= 2 视为较可靠。
    只做字符串特征判断，不依赖网络，任何站点都能调用。
    """
    if not html:
        return "generic", 0, "空页面"
    s = html.lower()

    # 苹果CMS：player_aaaa / api.php/vod / vod_detail
    if "player_aaaa" in s or "api.php/vod" in s or "vod_detail" in s or "vod-detail" in s:
        return "maccms", 3, "检测到 player_aaaa / 苹果CMS API 特征"

    # KVS：video_<n>_url / data-item-id / list_videos 分页 / /video/NNN
    if re.search(r"video_(?:alt_)?url\d*\s*:", html, re.I) or \
       "data-item-id=" in s or "list_videos" in s or "function=get_block" in s:
        if re.search(r"/video/\d+", s) or "kvs" in s or "ptx" in s:
            return "kvs", 3, "检测到 KVS 视频变量/分页特征"
        return "kvs", 2, "检测到 KVS 分页特征"

    # WordPress / Vidorev：wp-content + /info-N.html 或 video_url
    if "wp-content" in s and ("info-" in s or "video_url" in s or "vidorev" in s):
        return "wordpress", 3, "检测到 WordPress / Vidorev 特征"
    if "wp-content" in s and re.search(r"/info-\d+\.html", s):
        return "wordpress", 2, "检测到 WordPress 特征"

    # missav：packed JS eval + surrit CDN / missav 标识
    if "surrit" in s or ("eval(function(p,a,c,k,e,d)" in s and "m3u8" in s):
        return "missav", 3, "检测到 packed JS / surrit CDN 特征"

    # 通用兜底特征
    if re.search(r"<video[^>]+src=", html, re.I) or ".m3u8" in s or ".mp4" in s:
        return "generic", 1, "仅检测到通用 video/m3u8/mp4 标签"
    return "generic", 0, "未匹配到已知程序特征"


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
