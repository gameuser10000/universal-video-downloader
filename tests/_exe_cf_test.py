#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包版 CLI 的浏览器绕过验证：本地 CF fixture + EXE --probe。"""
import os
import sys
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "release", "通用视频下载器_CLI.exe")

GOOD = """<!doctype html><html><head><title>ExeFixture Video</title></head>
<body><h1>ExeFixture Video</h1><video src="/media/v.mp4"></video></body></html>"""
CHALLENGE = """<!doctype html><html><head><title>Just a moment...</title></head>
<body><div id="cf-challenge-running">Checking your browser before accessing</div>
<script>document.cookie='cf_clearance=exe_fixture;path=/';
setTimeout(function(){document.body.innerHTML='<title>ExeFixture Video</title><h1>ExeFixture Video</h1><video src="/media/v.mp4"></video>';},300);
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        ok = "cf_clearance=exe_fixture" in self.headers.get("Cookie", "")
        body = (GOOD if ok else CHALLENGE).encode("utf-8")
        self.send_response(200 if ok else 403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    if not os.path.isfile(EXE):
        print("EXE 不存在:", EXE)
        sys.exit(1)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/watch/exe" % srv.server_address[1]
    env = dict(os.environ)
    env["CF_BYPASS_MODE"] = "auto"
    env["CF_HEADLESS"] = "1"
    env["CF_WAIT_MS"] = "8000"
    env["CF_COOKIE_FILE"] = os.path.join(ROOT, "tests", "_exe_cf_cookies.json")
    print("[*] EXE 绕过测试:", url)
    try:
        p = subprocess.run([EXE, url, "--probe"], env=env, cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=180)
        out = (p.stdout or "") + (p.stderr or "")
        with open(os.path.join(ROOT, "tests", "_exe_cf_out.txt"), "w", encoding="utf-8") as f:
            f.write(out)
        ok = ("ExeFixture Video" in out) and ("Cookie" in out)
        sys.stdout.buffer.write(("[*] 结果: %s exit=%s\n" % ("PASS" if ok else "FAIL", p.returncode)).encode("utf-8"))
        if not ok:
            sys.exit(1)
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
