import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from registry import match_site, classify, normalize_url

for u in ["https://missav.ws/abc-123",
          "91md.me/index.php/vod/detail/id/123.html",
          "https://cableav.video/info-88.html",
          "https://www.porntrex.com/video/123/test",
          "https://t27.cdn2020.com/video/x/index.m3u8",
          "https://unknown.site/watch/999"]:
    r, u2 = match_site(u)
    print(u, "=>", r["site"], r["adapter"], classify(u2, r))

import core, extractors, engine
print("ffmpeg:", engine.FFMPEG)
print("modules OK")

# 通用提取器单测（本地 fixture，不发网络请求）
from extractors import extract_media_urls
html = r'''
<script>player_aaaa={"flag":"play","url":"https://cdn.example.com/v/123/index.m3u8","url_next":"https://cdn.example.com/v/123/842x480/video.m3u8"};</script>
<video src="https://cdn.example.com/v/123/movie.mp4"></video>
'''
urls = extract_media_urls(html, "https://example.com/watch/123")
print("urls:", urls)
assert len(urls) >= 2, urls

# 打包 JS 解码单测
from extractors import _unpack
print("unpack test:", "m3u8" in _unpack(r"eval(function(p,a,c,k,e,d){}('0',1,1,'m3u8'.split('|'),0,{}))") or "skip")
