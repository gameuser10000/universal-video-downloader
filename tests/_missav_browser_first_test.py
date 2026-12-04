#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：missav 详情页优先走浏览器通道，不依赖普通 HTTP（避免 403）。"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import extractors  # noqa
from registry import match_site  # noqa

calls = {"browser": 0, "http": 0}
def fake_browser(url, referer="", tries=2):
    calls["browser"] += 1
    # 模拟浏览器拿到的含 packed JS 的页面
    class R:
        text = ("<html><script>eval(function(p,a,c,k,e,d){return p}("
                "'f=\\'8://c.7.6/5-4-3-2-1/e.0\\';',16,16,"
                "'m3u8|4e9c76d3c990|945a|46d5|fb44|f315f066|com|surrit|https|video|"
                "842x480|source1280||source842|playlist|source'.split('|'),0,{}))</script></html>")
    return R()
extractors.fetch_page_via_browser = fake_browser

# 让普通 HTTP 抛异常（如果被调用会失败）
class BadClient:
    def __init__(self, *a, **k): pass
    def get(self, *a, **k): calls["http"] += 1; raise RuntimeError("should not call HTTP")
extractors.Client = BadClient

url = "https://missav.ai/ppbd-046"
rule, _ = match_site(url)
r = extractors.resolve_single(url, rule)

assert calls["browser"] >= 1, "应走浏览器通道"
assert calls["http"] == 0, "不应调用普通 HTTP"
assert r and r.get("media_url", "").endswith(".m3u8"), r
print("media:", r["media_url"][:100])
print("PASS: missav 详情页优先浏览器，无 HTTP 403")
