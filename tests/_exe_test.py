"""验证打包后的 CLI exe：起本地 fixture，跑 exe 下载，检查文件。"""
import os, sys, subprocess, threading, tempfile, http.server, socketserver

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(HERE, "release", "通用视频下载器_CLI.exe")
PORT = 18763
BASE = "http://127.0.0.1:%d" % PORT
MP4 = b"EXE_TEST_DATA" * 300

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/watch/1":
            body = ('<html><title>EXE Fixture</title><script>player_aaaa={"url":"%s/v.mp4"};</script></html>' % BASE).encode()
        elif self.path == "/v.mp4":
            body = MP4
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass

srv = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

outdir = tempfile.mkdtemp(prefix="exe-test-")
print("EXE:", EXE, os.path.exists(EXE))
r = subprocess.run([EXE, BASE + "/watch/1", "--outdir", outdir], capture_output=True, timeout=120)
out = r.stdout.decode("utf-8", errors="replace") + r.stderr.decode("utf-8", errors="replace")
print("exit:", r.returncode)
print(out[:3000].encode("gbk", errors="replace").decode("gbk"))
assert r.returncode == 0, "exe 退出码非0"
files = [os.path.join(dp, f) for dp, _, fs in os.walk(outdir) for f in fs]
print("files:", files)
assert any(os.path.getsize(f) == len(MP4) for f in files), "下载文件内容不符"
srv.shutdown()
print("EXE E2E PASS")
