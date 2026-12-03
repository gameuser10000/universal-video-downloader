"""端到端测试：本地 fixture 服务器验证 通用识别 -> 解析 -> 下载 全链路"""
import os, sys, threading, tempfile, http.server, socketserver

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from core import run

PORT = 18761
BASE = "http://127.0.0.1:%d" % PORT
TS = b"\x47\x00\x01\x00" + b"\xff" * 2000  # 伪 TS 分片（remux 失败会退化改名）
MP4 = b"FAKEMP4DATA" * 500


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/watch/1":
            body = ('<html><head><title>Fixture Video - test</title></head><body>'
                    '<script>player_aaaa={"url":"%s/video/test.mp4"};</script>'
                    '</body></html>' % BASE).encode()
        elif self.path == "/video/test.mp4":
            body = MP4
        elif self.path == "/hls/index.m3u8":
            body = ("#EXTM3U\n#EXT-X-VERSION:3\n%s/hls/seg0.ts\n%s/hls/seg1.ts\n" % (BASE, BASE)).encode()
        elif self.path in ("/hls/seg0.ts", "/hls/seg1.ts"):
            body = TS
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

print("=== 测试1：mp4 直链详情页 ===")
outdir = tempfile.mkdtemp(prefix="udl-e2e-")
rule, items, results = run(BASE + "/watch/1", outdir=outdir)
assert items and items[0]["media_url"].endswith("test.mp4"), items
assert results[0][0] == "ok", results
assert os.path.getsize(results[0][1]) == len(MP4)
print("PASS:", results[0][1])

print("=== 测试2：m3u8 直链 ===")
rule, items, results = run(BASE + "/hls/index.m3u8", outdir=outdir)
assert results[0][0] == "ok", results
print("PASS:", results[0][1], os.path.getsize(results[0][1]))

print("=== 测试3：探测模式 ===")
rule, items, results = run(BASE + "/watch/1", probe=True)
assert not results and items
print("PASS: probe 返回 %d 条，未下载" % len(items))

srv.shutdown()
print("ALL E2E PASS")
