#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用下载引擎：m3u8 并发分片 / mp4 直链断点续传 / CDN 轮换 / ffmpeg remux。

所有站点专用脚本只负责「网址 -> 媒体信息」，实际落盘统一走这里。
"""
import os
import re
import sys
import time
import glob
import shutil
import random
import subprocess
from urllib.parse import urlparse, urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import requests
    import urllib3
    urllib3.disable_warnings()
except ImportError:
    sys.exit("缺少依赖: pip install requests")

# 顶层导入：确保 PyInstaller 静态分析能发现 cf_bypass（打包后动态 import 会失效）
try:
    import cf_bypass
except Exception:
    cf_bypass = None

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
VIDEOS_ROOT = os.getenv("VIDEOS_ROOT") or os.path.join(os.path.expanduser("~"), "videos")


def log(msg):
    s = "[*] " + str(msg)
    try:
        print(s, flush=True)
    except UnicodeEncodeError:
        print(s.encode("gbk", errors="ignore").decode("gbk"), flush=True)


def safe_name(s, n=90):
    return (re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(s).strip())[:n]) or "untitled"


# ---------------------------------------------------------------------------
# 磁盘空间自动换盘
# ---------------------------------------------------------------------------
def disk_free_bytes(path):
    """返回 path 所在盘的剩余字节数；失败返回 -1。"""
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(path))[0] + os.sep
        free = ctypes.c_ulonglong()
        total = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                ctypes.c_wchar_p(root), ctypes.byref(free),
                ctypes.byref(total), ctypes.byref(total)):
            return int(free.value)
        return -1
    except Exception:
        return -1


def fixed_drives():
    """枚举本机固定磁盘盘符（如 ['C:\\\\', 'D:\\\\']）。"""
    drives = []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                letter = chr(65 + i)
                root = letter + ":\\"
                if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:  # DRIVE_FIXED
                    drives.append(root)
    except Exception:
        pass
    return drives


def _configured_disks():
    raw = os.getenv("VIDEO_DISKS", "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    return None


def _migrate_path(old, new, logfn=None):
    """把已下载的临时文件/目录从 old 迁到 new（跨盘复制），返回是否成功。"""
    try:
        if not os.path.exists(old):
            os.makedirs(os.path.dirname(new), exist_ok=True)
            return True
        os.makedirs(os.path.dirname(new), exist_ok=True)
        if os.path.isdir(old):
            shutil.move(old, new)
        else:
            os.replace(old, new) if os.path.splitdrive(old)[0] == os.path.splitdrive(new)[0] else shutil.move(old, new)
        if logfn:
            logfn("  [自动换盘] 已迁移已下载数据 -> %s" % new)
        return True
    except Exception as e:
        if logfn:
            logfn("  [自动换盘] 迁移失败: %s" % str(e)[:80])
        return False


def ensure_disk_space(path, min_free=None, logfn=None):
    """磁盘剩余不足时自动切换到其他有空间的盘，保持相对目录结构。

    返回 (最终路径, 是否换盘)。候选盘来自 VIDEO_DISKS 环境变量或本机固定盘。
    需要预估空间时可用 min_free 指定字节数；默认取 CF_DISK_MIN_FREE（默认 2GB）。
    """
    try:
        if min_free is None:
            min_free = int(os.getenv("CF_DISK_MIN_FREE", str(2 * 1024 ** 3)))
        free = disk_free_bytes(path)
        if free < 0 or free >= min_free:
            return path, False
        # 计算相对子路径（去掉盘符和根目录）
        drive, tail = os.path.splitdrive(os.path.abspath(path))
        rel = tail.lstrip(os.sep)
        candidates = _configured_disks() or fixed_drives()
        current_root = (drive + os.sep).lower()
        for root in candidates:
            if root.lower() == current_root:
                continue
            if disk_free_bytes(root) >= min_free:
                new_path = os.path.join(root, rel)
                if logfn:
                    logfn("  [自动换盘] %s 剩余 %.1fGB 不足 %.1fGB，切换到 %s" % (
                        current_root.rstrip("\\"), free / 1024 ** 3,
                        min_free / 1024 ** 3, root.rstrip("\\")))
                return new_path, True
        if logfn:
            logfn("  [自动换盘] 所有磁盘剩余空间均不足（需 %.1fGB）" % (min_free / 1024 ** 3))
    except Exception:
        pass
    return path, False


def app_dir():
    """程序目录：打包后为 exe 所在目录，源码运行时为脚本所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_bin(name):
    exe = name + ".exe"
    base = app_dir()
    # 1) 随程序分发的 ffmpeg（exe 同目录 / _internal）
    for p in (os.path.join(base, exe), os.path.join(base, "_internal", exe)):
        if os.path.isfile(p):
            return p
    # 2) winget 安装的完整路径
    pattern = "%LOCALAPPDATA%\\Microsoft\\WinGet\\Packages\\Gyan.FFmpeg*\\**\\" + exe
    cands = glob.glob(os.path.expandvars(pattern), recursive=True)
    if cands:
        return cands[0]
    # 3) PATH
    try:
        if subprocess.run(["where", name], capture_output=True).returncode == 0:
            return name
    except Exception:
        pass
    return None


FFMPEG = find_bin("ffmpeg")
FFPROBE = find_bin("ffprobe")


class Client:
    """带重试/限速的统一 HTTP 客户端，Referer 与 UA 按站点注入。

    Cloudflare / 反爬兜底：普通请求被 403/429/503 或返回 challenge 页面时，
    自动切到 cf_bypass 的浏览器自动化通道，拿到 HTML 与 Cookie 后交还本会话。
    """

    MEDIA_EXT = (".m3u8", ".mp4", ".mkv", ".webm", ".ts", ".m4s")

    def __init__(self, referer="", origin="", extra_headers=None, timeout=25, retries=4, delay=0.4):
        self.s = requests.Session()
        self.referer = referer
        self.origin = origin
        self.extra = extra_headers or {}
        self.timeout = timeout
        self.retries = retries
        self.delay = delay
        # 复用浏览器绕过已保存的 Cookie（如 cf_clearance），减少重复开浏览器
        if cf_bypass is not None:
            try:
                cf_bypass.load_cookies()
                cf_bypass.adopt_cookies(self.s)
            except Exception:
                pass

    @staticmethod
    def _is_media(url):
        u = (url or "").split("?", 1)[0].lower()
        return u.endswith(Client.MEDIA_EXT)

    def _browser_fallback(self, url):
        """浏览器绕过：仅对网页 HTML 生效；媒体直链保持 requests 高性能下载。"""
        if cf_bypass is None or not cf_bypass.enabled() or self._is_media(url):
            return None
        try:
            log("  [浏览器绕过] 切换自动化浏览器: %s" % url[:110])
            r = cf_bypass.fetch_html(
                url, ua=self.headers(url).get("User-Agent"),
                referer=self.referer, origin=self.origin,
            )
            if r is None:
                log("  [浏览器绕过] 未能通过，回退普通 HTTP")
                return None
            n = cf_bypass.adopt_cookies(self.s, url)
            log("  [浏览器绕过] 成功，已回传 %d 条 Cookie" % n)
            return r
        except Exception as e:
            log("  [浏览器绕过] 异常: %s" % str(e)[:100])
            return None

    def headers(self, url="", more=None):
        h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"}
        if self.referer:
            h["Referer"] = self.referer
        elif url:
            p = urlparse(url)
            h["Referer"] = "%s://%s/" % (p.scheme or "https", p.netloc)
        if self.origin:
            h["Origin"] = self.origin
        h.update(self.extra)
        if more:
            h.update(more)
        return h

    def get(self, url, stream=False, tries=None, **kw):
        last = None
        forced = bool(cf_bypass and cf_bypass.current_mode() == "force" and not self._is_media(url))
        if forced:
            r = self._browser_fallback(url)
            if r is not None:
                return r
        for i in range(tries or self.retries):
            try:
                r = self.s.get(url, headers=self.headers(url, kw.pop("headers", None)),
                               timeout=self.timeout, stream=stream, verify=False, **kw)
                if r.status_code == 200:
                    # 200 但内容是 challenge 页面（部分站点回包 200）
                    if not stream and not self._is_media(url) and cf_bypass and cf_bypass.enabled():
                        try:
                            if cf_bypass.is_cf_challenge(r.text, 200):
                                br = self._browser_fallback(url)
                                if br is not None:
                                    return br
                        except Exception:
                            pass
                    return r
                if r.status_code in (403, 429, 503):
                    br = self._browser_fallback(url)
                    if br is not None:
                        return br
                last = RuntimeError("HTTP %d" % r.status_code)
            except Exception as e:
                last = e
            time.sleep(0.5 * (i + 1))
        raise last if last else RuntimeError("fetch failed")

    def try_get(self, url, timeout=None, **kw):
        try:
            r = self.s.get(url, headers=self.headers(url, kw.pop("headers", None)),
                           timeout=timeout or self.timeout, verify=False, **kw)
            if r.status_code == 200:
                return r
            if r.status_code in (403, 429, 503):
                return self._browser_fallback(url)
        except Exception:
            pass
        return None

    def polite(self):
        time.sleep(self.delay + random.random() * self.delay)


def cdn_variants(url, domains=None):
    """把同一资源换到候选 CDN 域名（原域名优先）。"""
    p = urlparse(url)
    out = [url]
    for d in (domains or []):
        if d and d != p.netloc:
            out.append("%s://%s%s%s" % (p.scheme or "https", d, p.path, ("?" + p.query) if p.query else ""))
    return list(dict.fromkeys(out))


def valid_m3u(text):
    return bool(text and "#EXTM3U" in text and not text.lstrip().startswith("<"))


def fetch_page_via_browser(url, referer="", tries=2, logfn=None):
    """直接用浏览器通道抓页面（绕过 HTTP 层），失败返回 None。

    供 CF 站点的详情页解析使用：普通 HTTP 已被证明会 403 时才调用，
    避免先吃一次必失败的 403；多轮重试应对浏览器 Worker 偶发限流。
    """
    if cf_bypass is None or not cf_bypass.enabled():
        return None
    for i in range(1, max(1, tries) + 1):
        try:
            r = cf_bypass.fetch_html(url, referer=referer)
            if r is not None and r.text:
                return r
        except Exception:
            pass
        if i < tries:
            time.sleep(1.0 * i)
    return None


def quality_rank(quality):
    """画质档位 -> 序号：low=0 / mid=1 / high=2（未知按 low）。"""
    return {"low": 0, "mid": 1, "high": 2}.get(str(quality or "").lower(), 0)


def quality_order(count, quality):
    """给定候选数，返回按画质档位的尝试顺序（目标档优先，不可用再向低、向高回落）。"""
    if count <= 0:
        return []
    rank = quality_rank(quality)
    start = 0 if rank == 0 else (count - 1 if rank == 2 else count // 2)
    return ([start] + list(range(start - 1, -1, -1)) +
            list(range(start + 1, count)))


def resolve_playlist(body, url, client, cdns=None, quality="low"):
    """master playlist 选流 + 子流回落，返回 (最终URL, m3u文本)。"""
    working = url
    if not valid_m3u(body):
        base = re.sub(r"/playlist\.m3u8.*$", "/", working)
        if base == working:
            base = working.rsplit("/", 1)[0] + "/"
        for sub in ["640x360/video.m3u8", "842x480/video.m3u8", "360p/video.m3u8",
                    "480p/video.m3u8", "720p/video.m3u8", "index.m3u8", "video.m3u8"]:
            for u in cdn_variants(urljoin(base, sub), cdns):
                r = client.try_get(u, timeout=15)
                if r and valid_m3u(r.text):
                    log("  子流可用: %s" % u)
                    return u, r.text
        return working, body

    if "#EXT-X-STREAM-INF" in body:
        lines = body.splitlines()
        variants = []
        for i, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                bw = re.search(r"BANDWIDTH=(\d+)", line)
                bw = int(bw.group(1)) if bw else 0
                for nxt in lines[i + 1:]:
                    if nxt.strip() and not nxt.startswith("#"):
                        variants.append((bw, urljoin(working, nxt.strip())))
                        break
        if variants:
            variants.sort(key=lambda x: x[0])  # 码率升序
            for idx in quality_order(len(variants), quality):
                bw, sub = variants[idx]
                for u in cdn_variants(sub, cdns):
                    r = client.try_get(u, timeout=15)
                    if r and valid_m3u(r.text):
                        log("  选用码率 %s (%s) -> %s" % (bw, quality, u))
                        return u, r.text
    return working, body


def duration_of(path):
    if not FFPROBE:
        return 0
    try:
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=60)
        return float(r.stdout.strip())
    except Exception:
        return 0


def remux_to_mp4(ts_path, mp4_path):
    """TS -> 真 MP4（无损 remux），多套容错参数递增重试，失败退化改名。"""
    if not FFMPEG:
        log("  警告：未找到 ffmpeg，直接改名（非真 MP4）")
        os.replace(ts_path, mp4_path)
        return True

    src_dur = duration_of(ts_path)
    attempts = [
        (["-fflags", "+genpts"], ["-c", "copy", "-movflags", "+faststart"]),
        (["-fflags", "+genpts+igndts"], ["-avoid_negative_ts", "make_zero", "-c", "copy", "-movflags", "+faststart"]),
        (["-fflags", "+genpts+igndts+discardcorrupt"],
         ["-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096", "-c", "copy", "-movflags", "+faststart"]),
    ]
    tmp_out = mp4_path + ".remuxing.mp4"
    for i, (in_opts, out_opts) in enumerate(attempts, 1):
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
            cmd = [FFMPEG, "-y", "-v", "error"] + in_opts + ["-i", ts_path] + out_opts + [tmp_out]
            r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=7200)
            if r.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 1024:
                fmt = ""
                if FFPROBE:
                    v = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=format_name",
                                        "-of", "default=nw=1:nk=1", tmp_out], capture_output=True,
                                       encoding="utf-8", errors="replace", timeout=30)
                    fmt = v.stdout.strip().lower()
                odur = duration_of(tmp_out)
                if "mp4" in fmt and (not src_dur or odur >= src_dur * 0.95):
                    os.replace(tmp_out, mp4_path)
                    return True
                log("  remux 第%d次输出不合格 (容器=%s)" % (i, fmt or "?"))
            else:
                log("  remux 第%d次失败: %s" % (i, (r.stderr or "")[:80]))
        except Exception as e:
            log("  remux 第%d次异常: %s" % (i, str(e)[:80]))
        finally:
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except Exception:
                    pass
    shutil.move(ts_path, mp4_path)
    return True


def download_m3u8(url, path, cdns=None, workers=32, quality="low", referer="", origin="", on_path_change=None):
    """并发分片下载 m3u8，支持断点、CDN 轮换与磁盘空间不足自动换盘。

    on_path_change(new_path) 可选：换盘后回调，供调用方更新索引中的路径。
    """
    client = Client(referer=referer, origin=origin)
    try:
        body = ""
        working = url
        for u in cdn_variants(url, cdns):
            r = client.try_get(u, timeout=20)
            if r and valid_m3u(r.text):
                working, body = u, r.text
                break
        if not valid_m3u(body):
            log("  主地址不可用，尝试子流...")
        working, body = resolve_playlist(body, working, client, cdns, quality)
        if not valid_m3u(body):
            return False

        segs = [urljoin(working, l.strip()) for l in body.splitlines()
                if l.strip() and not l.startswith("#")]
        if not segs:
            return False

        tmp = path + ".parts"
        os.makedirs(tmp, exist_ok=True)

        def dl(pair):
            i, u, target_dir = pair
            f = os.path.join(target_dir, "%06d.ts" % i)
            if os.path.exists(f) and os.path.getsize(f) > 0:
                return True
            for cu in cdn_variants(u, cdns):
                for attempt in range(2):
                    try:
                        rr = client.s.get(cu, headers=client.headers(cu), timeout=30, verify=False)
                        if rr.status_code == 200 and rr.content:
                            with open(f, "wb") as fh:
                                fh.write(rr.content)
                            return True
                    except Exception:
                        pass
                    time.sleep(0.5 * (attempt + 1))
            log("    分片%d下载失败" % i)
            return False

        # 分批下载：每批完成后检查磁盘空间，不足则把已下载分片迁移到新盘继续
        results = []
        batch = max(1, workers * 2)
        for start_i in range(0, len(segs), batch):
            chunk = [(i, u, tmp) for i, u in enumerate(segs[start_i:start_i + batch], start_i)]
            with ThreadPoolExecutor(max_workers=workers) as ex:
                results.extend(list(ex.map(dl, chunk)))
            # 预估剩余分片所需空间：已下分片平均大小 × 剩余分片数
            try:
                cached = [os.path.getsize(os.path.join(tmp, f)) for f in os.listdir(tmp)
                          if f.endswith(".ts") and os.path.getsize(os.path.join(tmp, f)) > 0]
                avg = sum(cached) / len(cached) if cached else 5 * 1024 ** 2
                remaining = len(segs) - (start_i + batch)
                need = int(avg * max(0, remaining) * 1.15) + int(os.getenv("CF_DISK_MIN_FREE", str(2 * 1024 ** 3)))
                new_path, switched = ensure_disk_space(path, min_free=need, logfn=log)
                if switched:
                    new_tmp = new_path + ".parts"
                    if _migrate_path(tmp, new_tmp, logfn=log):
                        path, tmp = new_path, new_tmp
                        if on_path_change:
                            try:
                                on_path_change(path)
                            except Exception:
                                pass
            except Exception:
                pass
        got = sum(1 for x in results if x)
        if got < max(1, int(len(segs) * 0.9)):
            log("  仅 %d/%d 个分片下载成功，判定失败" % (got, len(segs)))
            shutil.rmtree(tmp, ignore_errors=True)
            return False

        ts_path = path + ".raw.ts"
        with open(ts_path, "wb") as out:
            for i in range(len(segs)):
                f = os.path.join(tmp, "%06d.ts" % i)
                if os.path.exists(f):
                    with open(f, "rb") as fh:
                        out.write(fh.read())
        shutil.rmtree(tmp, ignore_errors=True)
        ok = remux_to_mp4(ts_path, path)
        if os.path.exists(ts_path):
            os.remove(ts_path)
        if ok and (not os.path.exists(path) or os.path.getsize(path) < 1024):
            log("  输出文件过小，判定失败")
            if os.path.exists(path):
                os.remove(path)
            return False
        return ok
    except Exception as e:
        log("  m3u8 下载失败: %s" % str(e)[:100])
        return False


def download_direct(url, path, referer="", origin="", workers=1, size_check=True, retries=4, logfn=log, on_path_change=None):
    """mp4 直链下载，写临时 .part + 断点续传 + 空间不足自动换盘。

    on_path_change(new_path) 可选：换盘后回调，供调用方更新索引中的路径。
    """
    low = (url or "").lower()
    if low.startswith("magnet:") or "magnet:?" in low or "btih" in low or "keepshare" in low:
        logfn("  跳过磁力/种子伪直链（本工具仅支持 m3u8/mp4 直链）: %s" % url[:80])
        return False
    client = Client(referer=referer, origin=origin)
    part_path = path + ".part"
    last_err = ""
    for attempt in range(1, max(1, retries) + 1):
        # 每轮开始时按目标大小预检并换盘
        try:
            rh = client.s.head(url, headers=client.headers(url), timeout=20, verify=False, allow_redirects=True)
            need = int(rh.headers.get("Content-Length") or 0) or int(os.getenv("CF_DISK_MIN_FREE", str(2 * 1024 ** 3)))
            new_path, switched = ensure_disk_space(path, min_free=need, logfn=logfn)
            if switched:
                new_part = new_path + ".part"
                if _migrate_path(part_path, new_part, logfn=logfn):
                    path, part_path = new_path, new_part
                    if on_path_change:
                        try:
                            on_path_change(path)
                        except Exception:
                            pass
        except Exception:
            pass
        start = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        headers = {"Range": "bytes=%d-" % start} if start else {}
        try:
            r = client.s.get(url, headers=client.headers(url, headers), timeout=(20, 90),
                             stream=True, verify=False, allow_redirects=True)
            if r.status_code == 416 and start > 0:
                os.replace(part_path, path)
                return True
            if r.status_code not in (200, 206):
                last_err = "HTTP %d" % r.status_code
                logfn("  直链第%d次返回 %s，重试..." % (attempt, last_err))
                time.sleep(1.5 * attempt)
                continue
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                last_err = "返回 HTML 非视频"
                logfn("  直链第%d次异常: %s" % (attempt, last_err))
                time.sleep(1.5 * attempt)
                continue

            # 若服务器返回 200（不支持 Range），从头写入
            if r.status_code == 200 and start > 0:
                start = 0
            cl = int(r.headers.get("Content-Length") or 0)
            total = (cl + start) if cl else 0
            mode = "ab" if (r.status_code == 206 and start > 0) else "wb"
            switched_mid = False
            new_path_mid = path
            with open(part_path, mode) as f:
                written = 0
                for chunk in r.iter_content(1024 * 512):
                    if not chunk:
                        continue
                    f.write(chunk)
                    written += len(chunk)
                    # 每 100MB 检查一次磁盘空间，不足则关闭当前文件、迁移后重开续写
                    if written >= 100 * 1024 ** 2:
                        written = 0
                        f.flush()
                        np, sw = ensure_disk_space(path, min_free=int(os.getenv("CF_DISK_MIN_FREE", str(2 * 1024 ** 3))), logfn=logfn)
                        if sw:
                            f.close()
                            new_part = np + ".part"
                            if _migrate_path(part_path, new_part, logfn=logfn):
                                path, part_path, switched_mid, new_path_mid = np, new_part, True, np
                                if on_path_change:
                                    try:
                                        on_path_change(path)
                                    except Exception:
                                        pass
                            # 重新打开继续写（追加）
                            f = open(part_path, "ab")
            got = os.path.getsize(part_path) if os.path.exists(part_path) else 0
            if (got >= total * 0.98) if (size_check and total) else got > 0:
                os.replace(part_path, path)
                return True
            last_err = "未下完 (%d/%d MB)" % (got // (1024 * 1024), total // (1024 * 1024))
            logfn("  直链第%d次中断: %s，续传重试..." % (attempt, last_err))
        except Exception as e:
            last_err = str(e)[:80]
            logfn("  直链第%d次异常: %s，续传重试..." % (attempt, last_err))
        time.sleep(1.5 * attempt)
    logfn("  直链下载失败: %s" % last_err)
    return False


def already_done(path, min_mb=1):
    return os.path.exists(path) and os.path.getsize(path) > min_mb * 1024 * 1024
