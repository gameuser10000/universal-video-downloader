import os
import sys
import shutil
import tempfile
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import indexer

FAKE_MP4 = b"\x00\x00\x00\x20ftypisom" + b"0" * (1024 * 64)


class MockActorSite(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path in ("/actor/alice/", "/actor/alice/?page=1"):
            html = """<html><head><title>Alice - Actor Page</title></head><body>
            <a href="/video/101" title="Alice Video 2024 Part 1">Alice Video 2024 Part 1</a>
            <a href="/video/102" title="Alice Video 2025 Part 2">Alice Video 2025 Part 2</a>
            <a rel="next" href="/actor/alice/?page=2">Next</a>
            </body></html>"""
            self._send(200, html.encode("utf-8"), "text/html")
        elif self.path == "/actor/alice/?page=2":
            html = """<html><head><title>Alice - Page 2</title></head><body>
            <a href="/video/103" title="Alice Video 2024 Part 3">Alice Video 2024 Part 3</a>
            </body></html>"""
            self._send(200, html.encode("utf-8"), "text/html")
        elif self.path == "/actor/bob/":
            html = """<html><head><title>Bob - Actor Page</title></head><body>
            <a href="/video/201" title="Bob Video 2025">Bob Video 2025</a>
            </body></html>"""
            self._send(200, html.encode("utf-8"), "text/html")
        elif self.path.startswith("/actor/alice/?page="):
            self._send(200, b"<html><body>No more videos</body></html>", "text/html")
        elif self.path.startswith("/video/"):
            vid = self.path.rsplit("/", 1)[-1]
            html = f"""<html><head><title>Title {vid}</title></head><body>
            <video src="/media/{vid}.mp4"></video></body></html>"""
            self._send(200, html.encode("utf-8"), "text/html")
        elif self.path.startswith("/media/"):
            self._send(200, FAKE_MP4, "video/mp4")
        else:
            self._send(404, b"not found", "text/plain")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    srv = HTTPServer(("127.0.0.1", 0), MockActorSite)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    tmp_out = tempfile.mkdtemp(prefix="idx_test_")
    created_id = None
    try:
        url = f"http://127.0.0.1:{port}/actor/alice/"
        prog_events = []
        data, added = indexer.build_or_update_index(
            url, actor_name="AliceTest", max_pages=0,
            progress_fn=lambda pg, total, cnt: prog_events.append((pg, total, cnt)),
        )
        created_id = data["id"]
        assert added == 3, f"expected 3 added, got {added}"
        assert len(data["items"]) == 3
        assert prog_events and prog_events[-1] == (2, 2, 3), f"unexpected progress events: {prog_events}"

        # 增量更新应新增 0 条
        data2, added2 = indexer.build_or_update_index(url, actor_name="AliceTest", max_pages=0)
        assert added2 == 0 and len(data2["items"]) == 3

        # 验证年份统计
        years, unk = indexer.index_years(data2)
        assert dict(years) == {"2024": 2, "2025": 1} and unk == 0, f"unexpected years: {years}, {unk}"

        # 按年份筛选下载：先只下载 2024 年（应只下 2 部）
        ok_y, skip_y, fail_y = indexer.download_index(created_id, outdir=tmp_out, seg_workers=4, year_filter="2024")
        assert ok_y == 2 and fail_y == 0, f"expected 2 ok for 2024, got ok={ok_y}, skip={skip_y}, fail={fail_y}"

        # 再一键下载全部：应只补下剩下的 2025 年 1 部
        ok, skip, fail = indexer.download_index(created_id, outdir=tmp_out, seg_workers=4)
        assert ok == 1 and fail == 0, f"expected 1 remaining ok, got ok={ok}, skip={skip}, fail={fail}"

        # 再次下载应全部跳过/已完成
        ok2, skip2, fail2 = indexer.download_index(created_id, outdir=tmp_out, seg_workers=4)
        assert ok2 == 0 and fail2 == 0

        # 验证目录结构 <outdir>/generic/AliceTest/*.mp4
        actor_dir = indexer.actor_output_dir(data2, outdir=tmp_out)
        mp4s = [f for f in os.listdir(actor_dir) if f.endswith(".mp4")]
        assert len(mp4s) == 3, f"expected 3 mp4s in {actor_dir}, got {mp4s}"
        # 验证多演员批量并发索引
        raw = f"AliceTest | http://127.0.0.1:{port}/actor/alice/\nBobTest | http://127.0.0.1:{port}/actor/bob/"
        entries = indexer.parse_actor_entries(raw)
        assert len(entries) == 2
        ok_b, fail_b, added_b, last_id = indexer.build_or_update_batch(entries, max_workers=2)
        assert ok_b == 2 and fail_b == 0 and added_b == 1, f"batch failed: {(ok_b, fail_b, added_b)}"
        bob_id = "generic_BobTest"
        indexer.delete_index(bob_id)

        print("INDEX TEST OK:", len(mp4s), "videos downloaded to", actor_dir)
    finally:
        if created_id:
            indexer.delete_index(created_id)
        shutil.rmtree(tmp_out, ignore_errors=True)
        srv.shutdown()


if __name__ == "__main__":
    main()
