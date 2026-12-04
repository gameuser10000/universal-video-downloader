#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""站点适配器集合：把任意网址解析成统一的视频条目列表。

统一条目结构:
  {"title": str, "page_url": str, "media_url": str, "cover": str, "date": str, "site": str}
"""
import re
import json
import time
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse, unquote, quote

from engine import Client, log, cdn_variants, quality_order, fetch_page_via_browser


def _text(r):
    try:
        r.encoding = r.apparent_encoding or "utf-8"
        return r.text
    except Exception:
        return r.text or ""


def _title_from(html, fallback="video"):
    for pat in [r"<title>([^<]+)</title>", r'property="og:title"\s+content="([^"]+)"',
                r'<h1[^>]*>([^<]+)</h1>']:
        m = re.search(pat, html, re.I | re.S)
        if m:
            t = re.sub(r"\s+", " ", m.group(1)).strip()
            t = re.split(r"\s+[-|]\s+", t)[0].strip()
            if t:
                return t[:90]
    return fallback


def _date_from(html):
    # 只认有明确语义的发布日期标记。
    # 不能用裸 \d{4}-\d{2}-\d{2} 兜底：页面上的截图文件名（如 Screenshot 2026-06-08.png）
    # 会被误当成发布日期，导致 2021 的视频被标成 2026。
    for pat in [
        r'(?:發行|发行)日期.{0,100}?<time[^>]*datetime="((?:19|20)\d{2}-\d{2}-\d{2})',
        r'og:video:release_date["\']\s+content="((?:19|20)\d{2}-\d{2}-\d{2})"',
        r'"datePublished"\s*:\s*"((?:19|20)\d{2}-\d{2}-\d{2})"',
        r'"uploadDate"\s*:\s*"((?:19|20)\d{2}-\d{2}-\d{2})"',
        r'<time[^>]+datetime="((?:19|20)\d{2}-\d{2}-\d{2})"[^>]*>\s*(?:发布|發行|Published)',
    ]:
        m = re.search(pat, html, re.I | re.S)
        if m:
            return m.group(1) if m.lastindex else m.group(0)
    return ""


def _year_from_relative(text):
    """严格匹配相对时间短语（如 '3 years ago' / '12 hours ago' / '2天前'），避免误匹配 HTML/CSS。"""
    if not text:
        return ""
    clean = _clean_text(text).lower()
    now = datetime.now()
    if re.search(r"\b(?:just\s+now|today)\b|今天|刚刚", clean):
        return str(now.year)
    if re.search(r"\byesterday\b|昨天", clean):
        return str((now - timedelta(days=1)).year)
    if re.search(r"\b\d+\s*(?:second|sec|minute|min|hour|hr)s?\s+ago\b|\d+\s*(?:秒|分钟|小时)前", clean):
        return str(now.year)
    m = re.search(r"\b(\d+)\s*(year|yr|month|mo|week|wk|day)s?\s+ago\b", clean)
    if not m:
        m = re.search(r"(\d+)\s*(年|个月|月|周|天)前", clean)
    if not m:
        return ""
    n = int(m.group(1))
    unit = m.group(2)
    if unit in ("year", "yr", "年"):
        return str(max(1990, now.year - n))
    if unit in ("month", "mo", "个月", "月"):
        return str((now - timedelta(days=n * 30)).year)
    if unit in ("week", "wk", "周"):
        return str((now - timedelta(days=n * 7)).year)
    if unit in ("day", "天"):
        return str((now - timedelta(days=n)).year)
    return ""


def _year_from_title(title):
    """从标题中提取合理年份（如 2018、2022），避免误匹配番号数字。"""
    if not title:
        return ""
    cur_y = datetime.now().year + 1
    for m in re.finditer(r"(?:^|[\s\-_\[\(\./])((?:199\d|20[0-3]\d))(?:$|[\s\-_\]\)\./])", title):
        y = int(m.group(1))
        if 1995 <= y <= cur_y:
            return str(y)
    return ""


def _abs(u, base):
    if not u:
        return ""
    u = str(u).replace("\\/", "/").replace("&amp;", "&")
    if u.startswith("//"):
        proto = urlparse(base).scheme or "https"
        return proto + ":" + u
    if u.startswith("http"):
        return u
    return urljoin(base, u)


def _uniq(seq):
    seen, out = set(), []
    for u in seq:
        if not u or u in seen:
            continue
        low = u.lower()
        # 排除磁力/种子伪直链（站点用 magnet: 冒充 mp4 链接，下载必然失败）
        if low.startswith("magnet:") or "magnet:?" in low or "btih" in low or "keepshare" in low:
            continue
        if re.search(r"\.(?:m3u8|mp4|mkv|webm|ts)(?:\?|$)", u, re.I):
            seen.add(u)
            out.append(u)
    return out


# ---------------------------------------------------------------------------
# 通用提取：覆盖苹果CMS player_aaaa / KVS video_url / DPlayer / <video> / 裸链
# ---------------------------------------------------------------------------
def extract_media_urls(html, base):
    found = []

    # player_aaaa = {...} 或 player_aaaa= {...}; 兼容单引号/双引号 JSON
    for m in re.finditer(r"player_aaaa\s*=\s*(\{)", html):
        s = m.start(1)
        depth, ins, esc, end = 0, False, False, None
        for i in range(s, len(html)):
            c = html[i]
            if ins:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    ins = False
                continue
            if c == '"':
                ins = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end:
            raw = html[s:end]
            raw = re.sub(r"([{,]\s*)([A-Za-z_]\w*)\s*:", r'\1"\2":', raw)
            try:
                obj = json.loads(raw)
                for k in ("url", "url_next"):
                    if obj.get(k):
                        found.append(_abs(obj[k], base))
            except Exception:
                for mm in re.finditer(r'["\'](?:url|url_next)["\']\s*:\s*["\']([^"\']+)["\']', raw):
                    found.append(_abs(mm.group(1), base))

    for pat in [
        r'(?:video_url|videoUrl|play_url|file|source)\s*[=:]\s*["\']([^"\']+\.(?:m3u8|mp4)[^"\']*)["\']',
        r'["\']url["\']\s*:\s*["\']([^"\']+\.(?:m3u8|mp4)[^"\']*)["\']',
        r'<(?:video|source)[^>]+src=["\']([^"\']+\.(?:m3u8|mp4)[^"\']*)["\']',
        r'((?:https?:)?//[^\s"\'<>]+\.(?:m3u8|mp4)(?:\?[^\s"\'<>]*)?)',
    ]:
        for m in re.finditer(pat, html, re.I):
            found.append(_abs(m.group(1), base))

    # eval 打包的 m3u8（missav 等）
    for m in re.finditer(r"eval\(function\(p,a,c,k,e,d\)", html):
        s = m.start()
        e = html.find(",0,{}))", s)
        if e < 0:
            continue
        seg = html[s:e + len(",0,{}))")]
        try:
            dec = _unpack(seg)
            for mm in re.finditer(r"https?://[^\s'\";]+\.m3u8[^\s'\";]*", dec):
                u = mm.group(0).replace("\\/", "/").rstrip("\\'\"")
                found.append(u)
        except Exception:
            pass

    return _uniq(found)


def _to36(n):
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    r = ""
    while n:
        r = chars[n % 36] + r
        n //= 36
    return r or "0"


def _unpack(seg):
    """解 dean Edwards packed JS：一次性替换 token，避免迭代替换互相污染。"""
    m = re.search(r"\}\('(.*?)',(\d+),(\d+),'(.*?)'\.split\('\|'\),0,\{\}\)\)", seg, re.S)
    if not m:
        return ""
    packed, a, words = m.group(1), int(m.group(2)), m.group(4).split("|")
    # 构建 token -> 词 映射（跳过空词与越界），一次性替换
    mapping = {}
    for i, w in enumerate(words):
        if not w:
            continue
        tok = _to36(i)
        mapping[tok] = w
    if not mapping:
        return ""
    pattern = re.compile(r"\b(" + "|".join(re.escape(t) for t in sorted(mapping, key=len, reverse=True)) + r")\b")
    return pattern.sub(lambda mm: mapping.get(mm.group(0), mm.group(0)), packed)


def generic_extract(client, url, rule, kind, pages=1, logfn=log):
    """通用兜底：支持直链、单视频页、列表页（抓同域详情链接）。"""
    u = url
    if kind == "direct":
        return [{"title": unquote(urlparse(u).path.split("/")[-1]) or "video", "page_url": u,
                 "media_url": u, "cover": "", "date": "", "site": rule["site"]}]

    r = client.get(u)
    html = _text(r)
    urls = extract_media_urls(html, u)
    title = _title_from(html)
    date = _date_from(html)

    if urls:
        return [{"title": title, "page_url": u, "media_url": urls[0],
                 "cover": "", "date": date, "site": rule["site"]}]

    # 列表页：抓同域详情页，逐个提取媒体地址
    if kind in ("list", "actress", "model", "search", "unknown"):
        links = []
        for m in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\']', html, re.I):
            href = _abs(m.group(1), u)
            if urlparse(href).netloc != urlparse(u).netloc:
                continue
            if any(x in href.lower() for x in ("/page/", "/categories", "/tag", "/search", "/genres", "/actresses")):
                continue
            if re.search(r"/(?:video|vod|detail|play|info|watch)[-/]|\d{4,}", href) and href not in links:
                links.append(href)
        items = []
        for link in links[:60]:
            try:
                rr = client.get(link)
                hh = _text(rr)
                mu = extract_media_urls(hh, link)
                if mu:
                    items.append({"title": _title_from(hh, link.split("/")[-1]), "page_url": link,
                                  "media_url": mu[0], "cover": "", "date": _date_from(hh),
                                  "site": rule["site"]})
            except Exception:
                pass
            client.polite()
        if items:
            return items
    return []


# ---------------------------------------------------------------------------
# 苹果CMS（91md 等）
# ---------------------------------------------------------------------------
def _maccms_play(client, page, rule):
    r = client.get(page)
    html = _text(r)
    urls = extract_media_urls(html, page)
    return urls


def maccms_extract(client, url, rule, kind, pages=1, logfn=log):
    if kind == "direct":
        return generic_extract(client, url, rule, kind, pages, logfn)
    if kind in ("detail", "unknown"):
        urls = _maccms_play(client, url, rule)
        if urls:
            return [{"title": _title_from(_text(client.get(url))), "page_url": url,
                     "media_url": urls[0], "cover": "", "date": "", "site": rule["site"]}]
        return []

    # 搜索/列表：API 优先
    items = []
    api = rule.get("api")
    if api and kind == "search":
        kw = re.search(r"[?&]wd=([^&]+)", url)
        keyword = unquote(kw.group(1)) if kw else urlparse(url).path.split("/")[-1]
        for pg in range(1, pages + 1):
            try:
                r = client.get(api.format(kw=quote(keyword), page=pg))
                data = r.json()
                for v in data.get("list", []):
                    items.append({"title": v.get("vod_name", "video"),
                                  "page_url": urljoin(rule.get("referer") or url, "/index.php/vod/detail/id/%s.html" % v.get("vod_id")),
                                  "media_url": "", "cover": v.get("vod_pic", ""),
                                  "date": (v.get("vod_time") or "")[:10], "site": rule["site"]})
            except Exception:
                break
    if not items:
        r = client.get(url)
        html = _text(r)
        for m in re.finditer(r'<a[^>]+href=["\']([^"\']*(?:/vod/|/detail/)[^"\']*)["\']', html, re.I):
            link = _abs(m.group(1), url)
            items.append({"title": link.split("/")[-1], "page_url": link, "media_url": "",
                          "cover": "", "date": "", "site": rule["site"]})

    out = []
    for it in items[:60]:
        if not it["media_url"]:
            mus = _maccms_play(client, it["page_url"], rule)
            if not mus:
                continue
            it["media_url"] = mus[0]
        out.append(it)
        client.polite()
    return out


# ---------------------------------------------------------------------------
# WordPress / Vidorev（cableav）
# ---------------------------------------------------------------------------
def wordpress_extract(client, url, rule, kind, pages=1, logfn=log):
    if kind == "direct":
        return generic_extract(client, url, rule, kind, pages, logfn)
    if kind == "detail":
        r = client.get(url)
        html = _text(r)
        urls = extract_media_urls(html, url)
        if not urls:
            m = re.search(r'video_url\s*[=:]\s*["\']([^"\']+\.mp4[^"\']*)["\']', html, re.I)
            if m:
                urls = [_abs(m.group(1), url)]
        if urls:
            return [{"title": _title_from(html), "page_url": url, "media_url": urls[0],
                     "cover": "", "date": _date_from(html), "site": rule["site"]}]
        return []

    items = []
    page_urls = [url]
    if pages > 1:
        for pg in range(2, pages + 1):
            u = re.sub(r"/page/\d+", "", url).rstrip("/") + "/page/%d/" % pg
            page_urls.append(u)
    for pu in page_urls:
        r = client.get(pu)
        soup_html = _text(r)
        for m in re.finditer(r'<a[^>]+href=["\']([^"\']*/info-\d+\.html)["\'][^>]*>', soup_html, re.I):
            link = _abs(m.group(1), pu)
            if link not in [x["page_url"] for x in items]:
                items.append({"title": link.split("/")[-1], "page_url": link, "media_url": "",
                              "cover": "", "date": "", "site": rule["site"]})
        client.polite()
    out = []
    for it in items[:60]:
        r = client.get(it["page_url"])
        html = _text(r)
        urls = extract_media_urls(html, it["page_url"])
        if urls:
            it["media_url"] = urls[0]
            it["title"] = _title_from(html, it["title"])
            out.append(it)
        client.polite()
    return out


# ---------------------------------------------------------------------------
# KVS（porntrex）
# ---------------------------------------------------------------------------
def _parse_res_score(text, url=""):
    s = (text or "") + " " + (url or "")
    if re.search(r"4k|2160", s, re.I):
        return 2160
    m = re.search(r"(\d{3,4})\s*p", s, re.I)
    if m:
        return int(m.group(1))
    return 0


def _pick_kvs_media(html, base, quality="low"):
    """从 KVS 详情页提取所有清晰度 mp4，按 quality='low'/'mid'/'high' 选择流，返回 (url, label)。"""
    texts = {}
    for m in re.finditer(r"(video_(?:alt_)?url\d*)_text\s*:\s*['\"]([^'\"]+)['\"]", html, re.I):
        texts[m.group(1)] = m.group(2).strip()

    cands = []
    seen = set()
    for m in re.finditer(r"(video_(?:alt_)?url\d*)\s*:\s*['\"]([^'\"]+)['\"]", html, re.I):
        key, raw = m.group(1), m.group(2).strip()
        if not raw or raw.startswith("function/"):
            continue
        u = _abs(raw, base)
        if not u or u in seen:
            continue
        if "preview" in u.lower():
            continue
        seen.add(u)
        lbl = texts.get(key, "")
        cands.append((_parse_res_score(lbl, u), u, lbl))

    if cands:
        cands.sort(key=lambda x: x[0])  # 分辨率升序
        score, best_u, best_lbl = cands[quality_order(len(cands), quality)[0]]
        return best_u, best_lbl or ("%dp" % score if score else "")

    urls = [u for u in extract_media_urls(html, base) if "preview" not in u.lower()]
    if urls:
        scored = [(_parse_res_score("", u), u) for u in urls]
        scored.sort(key=lambda x: x[0])
        s, u = scored[quality_order(len(scored), quality)[0]]
        return u, ("%dp" % s if s else "")
    return "", ""


def kvs_extract(client, url, rule, kind, pages=1, logfn=log, quality="low"):
    if kind == "direct":
        return generic_extract(client, url, rule, kind, pages, logfn)
    if kind == "detail":
        r = client.get(url)
        html = _text(r)
        best_url, qlabel = _pick_kvs_media(html, url, quality=quality)
        if best_url:
            return [{"title": _title_from(html), "page_url": url, "media_url": best_url,
                     "quality_label": qlabel, "cover": "", "date": _date_from(html), "site": rule["site"]}]
        return []

    items = []
    for pg in range(1, pages + 1):
        pu = url if pg == 1 else re.sub(r"/\d+/?$", "", url.rstrip("/")) + "/%d/" % pg
        r = client.get(pu)
        html = _text(r)
        for m in re.finditer(r'<a[^>]+href=["\']([^"\']*/video/[^"\']*)["\']', html, re.I):
            link = _abs(m.group(1), pu)
            if link not in [x["page_url"] for x in items]:
                items.append({"title": link.split("/")[-2] or "video", "page_url": link,
                              "media_url": "", "cover": "", "date": "", "site": rule["site"]})
        client.polite()
    out = []
    for it in items[:60]:
        r = client.get(it["page_url"])
        html = _text(r)
        best_url, qlabel = _pick_kvs_media(html, it["page_url"], quality=quality)
        if best_url:
            it["media_url"] = best_url
            it["quality_label"] = qlabel
            it["title"] = _title_from(html, it["title"])
            out.append(it)
        client.polite()
    return out


# ---------------------------------------------------------------------------
# MissAV（CF 页面 / packed JS m3u8）
# ---------------------------------------------------------------------------
def missav_extract(client, url, rule, kind, pages=1, logfn=log):
    if kind == "direct":
        return generic_extract(client, url, rule, kind, pages, logfn)
    if kind == "detail":
        r = client.get(url)
        html = _text(r)
        urls = extract_media_urls(html, url)
        if urls:
            return [{"title": unquote(urlparse(url).path.split("/")[-1]), "page_url": url,
                     "media_url": urls[0], "cover": "", "date": _date_from(html), "site": rule["site"]}]
        logfn("  未提取到 m3u8：可能未过 Cloudflare，请先运行 启动调试浏览器.bat")
        return []

    # 演员页/列表：抓卡片链接
    r = client.get(url)
    html = _text(r)
    links = []
    for m in re.finditer(r'class="thumbnail group"', html):
        seg = html[m.start():m.start() + 3000]
        a = re.search(r'<a[^>]+href=["\']([^"\']+)["\']', seg)
        if not a:
            continue
        href = _abs(a.group(1), url)
        if any(x in href.lower() for x in ("/categories", "/actresses", "/search", "/tag", "/video/")):
            continue
        if href not in links:
            links.append(href)

    items = []
    for link in links[:60]:
        try:
            rr = client.get(link)
            hh = _text(rr)
            urls = extract_media_urls(hh, link)
            if urls:
                items.append({"title": unquote(urlparse(link).path.split("/")[-1]),
                              "page_url": link, "media_url": urls[0], "cover": "",
                              "date": _date_from(hh), "site": rule["site"]})
        except Exception:
            pass
        client.polite()
    if not items:
        logfn("  列表为空：如 missav 受 CF 拦截，请过 CF 或用本地索引模式")
    return items


ADAPTERS = {
    "generic": generic_extract,
    "maccms": maccms_extract,
    "wordpress": wordpress_extract,
    "kvs": kvs_extract,
    "missav": missav_extract,
}


def resolve(url, rule, pages=1, logfn=log, quality="low"):
    from registry import classify
    kind = classify(url, rule)
    client = Client(referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                    extra_headers={"Accept-Language": "zh-CN,zh;q=0.9"})
    # pages <= 0 表示自动翻完所有页
    if pages <= 0 and kind not in ("direct", "detail"):
        _, cards = collect_listing_items(url, rule, max_pages=0, logfn=logfn)
        out = []
        for it in cards:
            if it.get("media_url"):
                out.append(it)
                continue
            try:
                res = resolve_single(it["page_url"], rule, logfn=logfn, quality=quality)
                if res and res.get("media_url"):
                    if not res.get("title") or res["title"] == "video":
                        res["title"] = it.get("title", "video")
                    out.append(res)
            except Exception:
                pass
            client.polite()
        return out
    adapter = rule.get("adapter", "generic")
    fn = ADAPTERS.get(adapter, generic_extract)
    if adapter == "kvs":
        return fn(client, url, rule, kind, pages=pages, logfn=logfn, quality=quality)
    return fn(client, url, rule, kind, pages=pages, logfn=logfn)


# ---------------------------------------------------------------------------
# 索引库专用：自动识别总页数 + 全量翻页收集视频条目 + 单条按需解析
# ---------------------------------------------------------------------------
def _clean_text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _kvs_pagination_info(html):
    """解析 KVS 站点（如 porntrex）的视频列表 AJAX 分页信息。"""
    if not html:
        return None
    m = re.search(
        r'<div[^>]+class="[^"]*pagination[^"]*"[^>]+id="(list_videos[^"]*)"[^>]*>(.*?)</div>\s*</div>',
        html, re.I | re.S,
    )
    seg = m.group(2) if m else html
    bm = re.search(r'data-block-id="(list_videos[^"]+)"', seg, re.I)
    if not bm:
        return None
    block_id = bm.group(1)
    max_pg = 0
    mm = re.search(r'data-max="(\d+)"', seg, re.I)
    if mm:
        max_pg = int(mm.group(1))
    # 解析 data-parameters / data-go，例如 sort_by:post_date;from:02
    params = {}
    from_key = "from"
    pm = re.search(r'data-(?:go|parameters)="([^"]+)"', seg, re.I)
    if pm:
        for part in pm.group(1).split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                k = k.strip()
                if k.startswith("from"):
                    from_key = k
                elif k:
                    params[k] = v.strip()
    # 也扫一遍所有 from:NN 作为最大页码兜底
    for fm in re.finditer(r'\b' + re.escape(from_key) + r':(\d{1,4})', seg, re.I):
        max_pg = max(max_pg, int(fm.group(1)))
    return {
        "block_id": block_id,
        "params": params,
        "from_key": from_key,
        "max_page": max_pg,
    }


def _detect_total_pages(html):
    """尝试从分页 HTML 自动识别最大页码，识别不到返回 0（将自动翻到末尾为止）。"""
    if not html:
        return 0
    kvs = _kvs_pagination_info(html)
    if kvs and kvs.get("max_page"):
        return min(kvs["max_page"], 500)
    nums = []
    for pat in [
        r'[?&]page=(\d{1,4})(?:[&#"\'\s]|$)',
        r'/page/(\d{1,4})(?:/|\.html|[?"\'\s]|$)',
        r'aria-label=["\'][^"\']*(?:page|第)\s*(\d{1,4})[^"\']*["\']',
        r'data-page=["\'](\d{1,4})["\']',
    ]:
        for m in re.finditer(pat, html, re.I):
            try:
                n = int(m.group(1))
                if 1 <= n <= 500:
                    nums.append(n)
            except ValueError:
                pass
    return max(nums) if nums else 0


def _next_page_url(url, html, adapter, pg):
    """根据页面 HTML 优先查找真实的下一页链接，找不到再按站点规则构造第 pg 页地址。"""
    if pg <= 1:
        return url

    # 0) KVS AJAX 分页（porntrex 等：mode=async&function=get_block）
    kvs = _kvs_pagination_info(html)
    if kvs:
        base = url.split("?", 1)[0]
        qs = ["mode=async", "function=get_block", "block_id=" + kvs["block_id"]]
        for k, v in kvs["params"].items():
            qs.append("%s=%s" % (k, v))
        qs.append("%s=%02d" % (kvs["from_key"], pg))
        return base + "?" + "&".join(qs)

    # 1) 优先从当前页 HTML 中提取真实的下一页链接（适用于绝大多数网站）
    if html:
        for pat in [
            r'<a[^>]+rel=["\']next["\'][^>]+href=["\']([^"\']+)["\']',
            r'<a[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']next["\']',
            r'<a[^>]+href=["\']([^"\']*(?:[?&]page=%d|/page/%d/?)(?:[&#]|$))["\']' % (pg, pg),
            r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>\s*(?:下一页|下頁|Next|›|»)\s*</a>',
        ]:
            m = re.search(pat, html, re.I)
            if m:
                cand = _abs(m.group(1), url)
                if cand and not cand.startswith("javascript:") and not cand.endswith("#videos"):
                    return cand

    # 2) 按站点规则构造
    if adapter == "missav":
        u = re.sub(r"([?&])page=\d+", r"\1page=%d" % pg, url)
        if u != url:
            return u
        return url + ("&page=%d" % pg if "?" in url else "?page=%d" % pg)
    if adapter == "kvs":
        base = re.sub(r"/\d+/?$", "", url.split("?", 1)[0].rstrip("/"))
        return "%s/%d/" % (base, pg)
    if adapter == "wordpress":
        base = re.sub(r"/page/\d+/?", "", url).rstrip("/")
        return "%s/page/%d/" % (base, pg)
    if adapter == "maccms":
        if "/page/" in url:
            return re.sub(r"/page/\d+", "/page/%d" % pg, url)
        if url.endswith(".html"):
            return url[:-5] + "/page/%d.html" % pg
    u = re.sub(r"([?&])page=\d+", r"\1page=%d" % pg, url)
    if u != url:
        return u
    if "/page/" in url:
        return re.sub(r"/page/\d+", "/page/%d" % pg, url)
    return url + ("&page=%d" % pg if "?" in url else "?page=%d" % pg)


def _extract_page_cards(html, page_url, rule, adapter):
    """从单个列表/演员页 HTML 提取视频卡片（取 page_url + title + date/year，不进详情页）。"""
    out = []
    seen = set()

    def add(href, title="", date="", year=""):
        link = _abs(href, page_url)
        if not link or link in seen:
            return
        seen.add(link)
        t = _clean_text(title) or unquote(urlparse(link).path.rstrip("/").split("/")[-1]) or "video"
        d = date or ""
        y = year or (d[:4] if len(d) >= 4 and d[:4].isdigit() else "") or _year_from_title(t)
        out.append({
            "title": t[:120],
            "page_url": link,
            "media_url": "",
            "cover": "",
            "date": d,
            "year": y,
            "site": rule["site"],
        })

    if adapter == "missav":
        for m in re.finditer(r'class="thumbnail group"', html):
            seg = html[m.start():m.start() + 3000]
            a = re.search(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>', seg, re.I)
            if not a:
                continue
            href = _abs(a.group(1), page_url)
            if any(x in href.lower() for x in ("/categories", "/actresses", "/search", "/tag", "/video/")):
                continue
            alt = re.search(r'alt=["\']([^"\']+)["\']', seg, re.I)
            title = alt.group(1) if alt else unquote(urlparse(href).path.rstrip("/").split("/")[-1])
            d = _date_from(seg)
            add(href, title, d, _year_from_relative(seg) if not d else "")
        return out

    if adapter == "kvs":
        # 优先按 KVS 视频卡片块提取，可同时拿到真实发布时间（如 2 years ago）
        starts = [m.start() for m in re.finditer(r'class="[^"]*\bthumb-item\b[^"]*"', html, re.I)]
        if not starts:
            starts = [m.start() for m in re.finditer(r'data-item-id="\d+"', html, re.I)]
        for i, st in enumerate(starts):
            end = starts[i + 1] if i + 1 < len(starts) else min(len(html), st + 10000)
            seg = html[st:min(end, st + 10000)]
            a = re.search(r'<a([^>]+href=["\']([^"\']*/video/[^"\']*)["\'][^>]*)>(.*?)</a>', seg, re.I | re.S)
            if not a:
                continue
            href = a.group(2)
            # 优先取 <p class="inf"><a ... title="...">
            tm = re.search(r'<p[^>]+class="inf"[^>]*>.*?title=["\']([^"\']+)["\']', seg, re.I | re.S)
            if not tm:
                tm = re.search(r'alt=["\']([^"\']+)["\']', seg, re.I)
            title = tm.group(1) if tm else _clean_text(a.group(3))
            d = _date_from(seg)
            y = ""
            if not d:
                lm = re.search(r'<ul[^>]+class="list-unstyled"[^>]*>\s*<li[^>]*>([^<]+)</li>', seg, re.I)
                if lm:
                    y = _year_from_relative(lm.group(1))
            add(href, title, d, y)
        if out:
            return out
        for m in re.finditer(r'<a([^>]+href=["\']([^"\']*/video/[^"\']*)["\'][^>]*)>(.*?)</a>', html, re.I | re.S):
            attrs, href, inner = m.group(1), m.group(2), m.group(3)
            tm = re.search(r'title=["\']([^"\']+)["\']', attrs, re.I)
            title = tm.group(1) if tm else _clean_text(inner)
            add(href, title)
        return out

    if adapter == "wordpress":
        for m in re.finditer(r'<a([^>]+href=["\']([^"\']*/info-\d+\.html)["\'][^>]*)>(.*?)</a>', html, re.I | re.S):
            attrs, href, inner = m.group(1), m.group(2), m.group(3)
            tm = re.search(r'title=["\']([^"\']+)["\']', attrs, re.I)
            title = tm.group(1) if tm else _clean_text(inner)
            add(href, title)
        return out

    if adapter == "maccms":
        for m in re.finditer(r'<a([^>]+href=["\']([^"\']*(?:/vod/(?:detail|play)/|/detail/)[^"\']*)["\'][^>]*)>(.*?)</a>',
                             html, re.I | re.S):
            attrs, href, inner = m.group(1), m.group(2), m.group(3)
            tm = re.search(r'title=["\']([^"\']+)["\']', attrs, re.I)
            title = tm.group(1) if tm else _clean_text(inner)
            add(href, title)
        return out

    # generic 兜底
    host = urlparse(page_url).netloc
    for m in re.finditer(r'<a([^>]+href=["\']([^"\']+)["\'][^>]*)>(.*?)</a>', html, re.I | re.S):
        attrs, href, inner = m.group(1), m.group(2), m.group(3)
        link = _abs(href, page_url)
        parsed = urlparse(link)
        if parsed.netloc != host:
            continue
        low = link.lower()
        if any(x in low for x in ("/page/", "/categories", "/tag", "/search", "/genres", "/actresses", "/models/")):
            continue
        if re.search(r"[?&]page=\d+", parsed.query, re.I):
            continue
        if re.search(r"/(?:video|vod|detail|play|info|watch)[-/]|\d{4,}", parsed.path):
            tm = re.search(r'title=["\']([^"\']+)["\']', attrs, re.I)
            title = tm.group(1) if tm else _clean_text(inner)
            add(link, title)
    return out


def collect_listing_items(url, rule, max_pages=0, logfn=log, cancel_event=None, progress_fn=None):
    """自动识别总页数并翻完演员页/搜索页/列表页的全部视频条目（不逐个进入详情页，速度极快）。

    max_pages=0 表示自动翻页直到最后一页（安全上限 500 页）。
    progress_fn(pg, total_pages, count) 可选（total_pages=0 表示动态探测中）。
    返回 (page_title, items)。
    """
    from registry import classify
    kind = classify(url, rule)
    adapter = rule.get("adapter", "generic")
    client = Client(referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                    extra_headers={"Accept-Language": "zh-CN,zh;q=0.9"})

    limit = max_pages if max_pages and max_pages > 0 else 500
    all_items = []
    seen = set()
    visited_pages = set()
    page_title = ""
    total_pages = 0

    def notify(pg, total, count):
        if not progress_fn:
            return
        try:
            progress_fn(pg, total, count)
        except TypeError:
            progress_fn(pg, count)

    # 苹果CMS 搜索页优先走 API 自动翻全页
    api = rule.get("api")
    if adapter == "maccms" and api and kind == "search":
        kw = re.search(r"[?&]wd=([^&]+)", url)
        keyword = unquote(kw.group(1)) if kw else urlparse(url).path.split("/")[-1]
        page_title = keyword
        for pg in range(1, limit + 1):
            if cancel_event and cancel_event.is_set():
                break
            try:
                r = client.get(api.format(kw=quote(keyword), page=pg))
                data = r.json()
                pc = int(data.get("pagecount") or 0)
                if pc > total_pages:
                    total_pages = min(pc, limit)
                rows = data.get("list", [])
                if not rows:
                    break
                added = 0
                for v in rows:
                    link = urljoin(rule.get("referer") or url,
                                   "/index.php/vod/detail/id/%s.html" % v.get("vod_id"))
                    if link in seen:
                        continue
                    seen.add(link)
                    all_items.append({
                        "title": v.get("vod_name", "video"),
                        "page_url": link,
                        "media_url": "",
                        "cover": v.get("vod_pic", ""),
                        "date": (v.get("vod_time") or "")[:10],
                        "site": rule["site"],
                    })
                    added += 1
                pg_str = "%d/%d" % (pg, total_pages) if total_pages else str(pg)
                logfn("  [索引] 第 %s 页新增 %d 条（累计 %d）" % (pg_str, added, len(all_items)))
                notify(pg, total_pages, len(all_items))
                if added == 0 or (total_pages and pg >= total_pages):
                    break
            except Exception as e:
                logfn("  [索引] 第 %d 页读取结束: %s" % (pg, str(e)[:80]))
                break
            client.polite()
        return page_title, all_items

    # 常规 HTML 自动翻全页
    cur_url = url
    last_html = ""
    for pg in range(1, limit + 1):
        if cancel_event and cancel_event.is_set():
            break
        if pg > 1:
            nxt = _next_page_url(url, last_html, adapter, pg)
            if not nxt or nxt == cur_url or nxt in visited_pages:
                break
            cur_url = nxt
        visited_pages.add(cur_url)
        # 单页请求失败不立刻当末尾：重试若干次（可能偶发 403/网络抖动），
        # 旧版遇一次失败就 break，导致 missav 这类站点索引在半路（如第80页）被截断。
        html = ""
        last_err = None
        for attempt in range(4):
            try:
                r = client.get(cur_url)
                html = _text(r)
                last_err = None
                break
            except Exception as e:
                last_err = e
                logfn("  [索引] 第 %d 页读取失败(%d/4): %s，重试..." % (pg, attempt + 1, str(e)[:50]))
                time.sleep(1.0 * (attempt + 1))
        if last_err is not None:
            if pg == 1:
                raise last_err
            logfn("  [索引] 第 %d 页连续失败，判定末尾" % pg)
            break

        last_html = html
        detected = _detect_total_pages(html)
        if detected > total_pages:
            total_pages = min(detected, limit)

        if pg == 1:
            page_title = _title_from(html, "")
            direct_urls = extract_media_urls(html, cur_url)
            cards = _extract_page_cards(html, cur_url, rule, adapter)
            if not cards and direct_urls:
                all_items.append({
                    "title": page_title or "video",
                    "page_url": cur_url,
                    "media_url": direct_urls[0],
                    "cover": "",
                    "date": _date_from(html),
                    "site": rule["site"],
                })
                notify(1, 1, 1)
                return page_title, all_items
        else:
            cards = _extract_page_cards(html, cur_url, rule, adapter)

        # 解析到 0 卡片但页面疑似 challenge/异常 → 再试一次，避免被 CF 拦截页截断
        if not cards and pg > 1 and not total_pages:
            for attempt in range(2):
                time.sleep(1.0 * (attempt + 1))
                try:
                    r = client.get(cur_url)
                    html = _text(r)
                    cards = _extract_page_cards(html, cur_url, rule, adapter)
                    if cards:
                        break
                except Exception:
                    pass

        added = 0
        for it in cards:
            if it["page_url"] not in seen:
                seen.add(it["page_url"])
                all_items.append(it)
                added += 1
        pg_str = "%d/%d" % (pg, total_pages) if total_pages else str(pg)
        logfn("  [索引] 第 %s 页新增 %d 条（累计 %d）" % (pg_str, added, len(all_items)))
        notify(pg, total_pages, len(all_items))
        if added == 0:
            # 只有确认已到已知末页才停；否则若还有下一页链接就继续，防止偶发空页截断
            if total_pages and pg >= total_pages:
                break
            if not re.search(r'rel=["\']next["\']', html, re.I):
                break
            logfn("  [索引] 第 %d 页解析到 0 条但仍有下一页，继续..." % pg)
            continue
        if total_pages and pg >= total_pages:
            # 再看当前页有没有显式 rel=next 指向更大页码，没有就精确结束
            if not re.search(r'rel=["\']next["\']', html, re.I):
                break
        if pg < limit:
            client.polite()

    return page_title, all_items


def resolve_single(page_url, rule, logfn=log, quality="low"):
    """解析单个视频详情页，返回包含 media_url 的条目字典，失败返回 None。"""
    client = Client(referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                    extra_headers={"Accept-Language": "zh-CN,zh;q=0.9"})
    adapter = rule.get("adapter", "generic")

    # MissAV：普通 HTTP 几乎必被 CF 拦截，直接走浏览器通道抓页面（带重试）
    if adapter == "missav":
        br = fetch_page_via_browser(page_url, referer=rule.get("referer", ""), tries=3)
        if br is not None:
            urls = extract_media_urls(br.text, page_url)
            if urls:
                return {
                    "title": _title_from(br.text, unquote(urlparse(page_url).path.split("/")[-1]) or "video"),
                    "page_url": page_url,
                    "media_url": urls[0],
                    "cover": "",
                    "date": _date_from(br.text),
                    "site": rule["site"],
                }

    fn = ADAPTERS.get(adapter, generic_extract)
    if adapter == "kvs":
        items = fn(client, page_url, rule, "detail", pages=1, logfn=logfn, quality=quality)
    else:
        items = fn(client, page_url, rule, "detail", pages=1, logfn=logfn)
    if items:
        return items[0]
    # 回退到通用媒体提取
    r = client.get(page_url)
    html = _text(r)
    urls = extract_media_urls(html, page_url)
    if urls:
        return {
            "title": _title_from(html, unquote(urlparse(page_url).path.split("/")[-1]) or "video"),
            "page_url": page_url,
            "media_url": urls[0],
            "cover": "",
            "date": _date_from(html),
            "site": rule["site"],
        }
    return None


def fetch_item_date(page_url, rule):
    """请求单个视频详情页提取发行日期和年份，返回 (date_str, year_str)。

    KVS（porntrex）详情页只有相对时间（如 "5 years ago"），且页面里混有相关视频的相对时间；
    必须只取主视频信息区 <div class="item"><span><i class="fa fa-calendar"></i><em class="badge">N years ago
    这一处，否则会抓到相关视频的年份。
    """
    client = Client(referer=rule.get("referer", ""), origin=rule.get("origin", ""),
                    extra_headers={"Accept-Language": "zh-CN,zh;q=0.9"}, retries=2)
    r = client.get(page_url)
    html = _text(r)
    d = _date_from(html)
    adapter = rule.get("adapter", "generic")
    if adapter == "kvs" and not d:
        # 主视频发布时间 badge：fa-calendar 后面紧跟的 em.badge
        m = re.search(r'fa-calendar[^>]*>\s*<em[^>]*>\s*([^<]*(?:ago|前))', html, re.I)
        if not m:
            m = re.search(r'<div[^>]*class="[^"]*item[^"]*"[^>]*>\s*<span>\s*<i[^>]*fa-calendar[^>]*>.*?<em[^>]*>\s*([^<]+)', html, re.I | re.S)
        if m:
            y = _year_from_relative(m.group(1))
            if y:
                return "", y
    y = d[:4] if len(d) >= 4 and d[:4].isdigit() else _year_from_relative(html)
    return d, y
