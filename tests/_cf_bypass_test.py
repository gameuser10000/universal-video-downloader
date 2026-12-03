#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""绕过功能测试：本地 fixture 模拟 CF challenge（403 + JS 改写），验证自动切换浏览器。"""
import os
import sys
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import Client  # noqa: E402
import cf_bypass  # noqa: E402

CHALLENGE_HTML = """<!doctype html><html><head><title>Just a moment...</title></head>
<body><div id="cf-challenge-running">Checking your browser before accessing</div>
<script>
document.cookie = 'cf_clearance=fixture_token; path=/';
setTimeout(function(){ document.body.innerHTML =
  '<title>Video Page</title><h1>Protected Video</h1><video src="/video.mp4"></video>'; }, 300);
</script></body></html>"""

GOOD_HTML = """<!doctype html><html><head><title>Video Page</title></head>
<body><h1>Protected Video</h1><video src="/video.mp4"></video></body></html>"""

# 无 Cookie -> 403 challenge；有 cf_clearance -> 200 正常页
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        cookie = self.headers.get("Cookie", "")
        if "cf_clearance=fixture_token" in cookie:
            body = GOOD_HTML.encode("utf-8")
            self.send_response(200)
        else:
            body = CHALLENGE_HTML.encode("utf-8")
            self.send_response(403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = "http://127.0.0.1:%d/protected" % srv.server_address[1]

    cf_bypass.configure(mode="auto", headless=True, wait_ms=8000)
    client = Client(retries=1)
    print("[*] 测试自动浏览器绕过:", url)
    try:
        r = client.get(url)
        html = r.text if hasattr(r, "text") else ""
        ok = "Protected Video" in html and "cf-challenge-running" not in html
        print("[*] 结果:", "PASS" if ok else "FAIL")
        print("[*] Cookie 数:", len(cf_bypass._state["cookies"]))
        if not ok:
            print(html[:500])
            sys.exit(1)
    finally:
        srv.shutdown()
        t.join(timeout=3)


if __name__ == "__main__":
    main()
