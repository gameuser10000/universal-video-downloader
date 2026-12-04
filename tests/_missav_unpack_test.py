#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：missav packed JS 解包 + 磁力伪直链过滤。"""
import os, sys, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from extractors import _unpack, extract_media_urls  # noqa

# 真实 missav packed JS 片段（token 迭代替换会互相污染的经典案例）
packed_seg = (
    "eval(function(p,a,c,k,e,d){return p}('f=\\'8://c.7.6/5-4-3-2-1/e.0\\';',16,16,"
    "'m3u8|4e9c76d3c990|945a|46d5|fb44|f315f066|com|surrit|https|video|"
    "842x480|source1280||source842|playlist|source'.split('|'),0,{}))"
)
dec = _unpack(packed_seg)
print("decoded:", dec[:200])
assert "https://video.surrit.com" in dec or "https://c.surrit.com" in dec, dec
assert "m3u8" in dec, dec
# 从解包结果提取 m3u8（模拟 extract_media_urls 的后处理）
urls = [u.rstrip("\\'\"") for u in re.findall(r"https?://[^\s'\";]+\.m3u8[^\s'\";]*", dec.replace("\\/", "/"))]
print("urls:", urls)
assert urls and all(u.endswith(".m3u8") for u in urls), urls

# 磁力伪直链过滤
fake = ("<video src='https://keepshare.org/p5uj7smo/magnet:?xt=urn:btih:ABC&dn=BEB-020'></video>"
        "<script>eval(function(p,a,c,k,e,d){}('x',1,1,'m3u8'.split('|'),0,{}))</script>")
out = extract_media_urls(fake, "https://missav.ai/beb-020")
print("filtered:", out)
assert not any("magnet" in u.lower() or "btih" in u.lower() for u in out), out

print("PASS: packed JS 解包 + 磁力过滤正确")
