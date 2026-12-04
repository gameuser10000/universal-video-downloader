#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：无内置规则时，按页面 HTML 特征自动识别适配器。"""
import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from registry import detect_adapter_by_html  # noqa

cases = [
    ("<script>var player_aaaa={url:'x'};</script>", "maccms"),
    ("<div data-item-id='123'></div><a href='/video/88'></a>", "kvs"),
    ("<link href='/wp-content/themes/x.css'><a href='/info-88.html'></a>", "wordpress"),
    ("<script>eval(function(p,a,c,k,e,d)...</script> surrit.com m3u8", "missav"),
    ("<video src='https://x/a.mp4'></video>", "generic"),
    ("<html><body>hello</body></html>", "generic"),
    ("", "generic"),
]
for html, expect in cases:
    got, conf, reason = detect_adapter_by_html(html, "https://unknown.site/")
    print("%-18s -> %-10s (conf=%d) %s" % (expect, got, conf, reason))
    assert got == expect, "期望 %s 实际 %s (%s)" % (expect, got, reason)

# 置信度：强特征应为高置信
assert detect_adapter_by_html(cases[0][0])[1] >= 2
assert detect_adapter_by_html(cases[4][0])[1] <= 1

# 智能匹配：未命中规则时应尝试指纹（用 monkeypatch 模拟页面抓取）
import core  # noqa
class FakeResp:
    text = "<script>var player_aaaa={url:'x'};</script>"
    status_code = 200
    def __getattr__(self, k): return None
core.Client = lambda **kw: type("C", (), {"get": lambda self, u: FakeResp()})()
rule, u, detected = core.match_site_smart("https://brand-new-site.com/watch/123")
print("smart rule adapter:", rule.get("adapter"), "detected:", detected)
assert rule.get("adapter") == "maccms", rule
assert detected and detected[0] == "maccms"

print("PASS: 未知站点自动指纹识别生效")
