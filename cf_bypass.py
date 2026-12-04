#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cloudflare / 反爬浏览器自动化绕过。

设计目标：作为 engine.Client 的兜底通道。普通 requests 遇到 403 / CF 拦截页时，
用 Playwright + 指纹伪装打开同一网址，等 challenge 通过后把页面 HTML 与
cf_clearance 等 Cookie 交还给 requests 会话，后续分片 / 直链下载继续走高性能的
requests，不必全程浏览器代理。

所有 Playwright 相关导入都是惰性的：未开启绕过时零依赖、零启动开销。
"""

import os
import re
import sys
import json
import time
import queue
import threading
from typing import Optional

# 顶层引用让 PyInstaller 静态分析发现 playwright（函数内动态 import 会被漏掉）
try:
    from playwright.sync_api import sync_playwright as _sync_playwright
except Exception:
    _sync_playwright = None

UA_DEFAULT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

# ---------------------------------------------------------------------------
# 配置（core.set_cf_mode / 环境变量均可改）
# ---------------------------------------------------------------------------
_state = {
    "mode": os.getenv("CF_BYPASS_MODE", "auto"),   # auto | force | off
    "headless": os.getenv("CF_HEADLESS", "1").lower() not in ("0", "false", "no"),
    "proxy": os.getenv("CF_PROXY", ""),
    "wait_ms": int(os.getenv("CF_WAIT_MS", "35000")),
    "cookie_file": os.getenv("CF_COOKIE_FILE", ""),
    "cookies": [],
}
_lock = threading.RLock()
_abort = threading.Event()  # 停止信号：让等待中的 challenge/队列任务尽快退出


def abort():
    """请求中止所有进行中与排队中的浏览器绕过任务（点「停止」时调用）。"""
    _abort.set()


def reset_abort():
    """开启新一轮任务时清除停止信号。"""
    _abort.clear()



def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def configure(mode=None, headless=None, proxy=None, wait_ms=None, cookie_file=None):
    if mode is not None:
        _state["mode"] = str(mode).lower()
    if headless is not None:
        _state["headless"] = bool(headless)
    if proxy is not None:
        _state["proxy"] = proxy
    if wait_ms is not None:
        _state["wait_ms"] = int(wait_ms)
    if cookie_file is not None:
        _state["cookie_file"] = cookie_file
        _state["cookies"] = []


def current_mode():
    return _state["mode"]


def enabled():
    return _state["mode"] != "off"


# ---------------------------------------------------------------------------
# Cookie 持久化
# ---------------------------------------------------------------------------
def _cookie_path():
    return _state["cookie_file"] or os.path.join(app_dir(), "cf_cookies.json")


def load_cookies():
    path = _cookie_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        cookies = data if isinstance(data, list) else data.get("cookies", [])
        _state["cookies"] = [c for c in cookies if isinstance(c, dict) and c.get("name")]
    except Exception:
        _state["cookies"] = []
    return _state["cookies"]


def save_cookies(cookies=None):
    if cookies is not None:
        _state["cookies"] = cookies
    try:
        with open(_cookie_path(), "w", encoding="utf-8") as f:
            json.dump(_state["cookies"], f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def adopt_cookies(session, url=""):
    """把浏览器拿到的 Cookie 注入 requests.Session，供分片/直链下载复用。"""
    try:
        import requests.cookies
    except Exception:
        return 0
    n = 0
    for c in _state["cookies"]:
        try:
            ck = requests.cookies.create_cookie(
                name=c["name"], value=c.get("value", ""), domain=c.get("domain"),
                path=c.get("path", "/"), expires=c.get("expires"),
                secure=bool(c.get("secure", False)),
                rest={"HttpOnly": bool(c.get("httpOnly", False))},
            )
            session.cookies.set_cookie(ck)
            n += 1
        except Exception:
            continue
    return n


# ---------------------------------------------------------------------------
# Challenge 检测 + 指纹伪装
# ---------------------------------------------------------------------------
CF_TITLE_MARKERS = (
    "just a moment", "checking your browser", "attention required! | cloudflare",
    "verifying you are human", "enable javascript and cookies",
)

CF_SELECTORS = [
    "#cf-challenge-running", ".cf-browser-verification", "#cf-wrapper",
    ".cf-challenge-running", "iframe[src*='challenges.cloudflare.com']",
    ".cf-turnstile", "input[name='cf-turnstile-response']",
    "#challenge-running", ".g-recaptcha", "#captcha-container",
]


def is_cf_challenge(text, status=200) -> bool:
    """根据 HTML 文本判断是否拦截页。

    注意：challenges.cloudflare.com / turnstile / ray id / __cf_chl_ 等标记在
    **通过验证后的正常页面**里也会残留（CSP 脚本、页脚、内嵌脚本），不能据此判定。
    只用拦截页独有的结构标记，避免把正常页误判成 challenge 而白等一轮。
    """
    if status in (429, 503):
        return True
    s = (text or "").lower()
    if not s:
        return False
    # 仅在真正拦截页出现的短语（正常内容页不含这些完整可见文案/DOM）
    strict = (
        "cf-challenge-running", "cf-browser-verification",
        "checking your browser before accessing",
        "attention required! | cloudflare",
        "just a moment...",
        "enable javascript and cookies to continue",
        "verifying you are human",
        "performance & security by cloudflare",
    )
    if any(m in s for m in strict):
        return True
    # 403 + CF 特征脚本才算挑战页
    if status == 403 and ("_cf_chl_opt" in s or "__cf_chl_" in s or "cf_chl_opt" in s):
        return True
    return False


STEALTH_SCRIPT = r"""
(() => {
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
  try { delete Object.getPrototypeOf(navigator).webdriver; } catch (e) {}
  if (!window.chrome) window.chrome = {};
  window.chrome.runtime = { onMessage: undefined, onConnect: undefined,
                            connect: () => {}, sendMessage: () => {} };
  window.chrome.csi = () => ({ onloadT: Date.now(), pageT: 1000, startE: 1 });
  window.chrome.loadTimes = () => ({
    commitLoadTime: Date.now()/1000, connectionInfo: 'h2',
    finishDocumentLoadTime: Date.now()/1000, finishLoadTime: Date.now()/1000,
    firstPaintTime: Date.now()/1000, firstPaintAfterLoadTime: 0,
    navigationType: 'Other', npnNegotiatedProtocol: 'h2', requestTime: 0,
    startLoadTime: Date.now()/1000, wasAlternateProtocolAvailable: false,
    wasFetchedViaSpdy: true
  });
  window.chrome.app = {
    isInstalled: false,
    InstallState: { DISABLED:'disabled', INSTALLED:'installed', NOT_INSTALLED:'not_installed' },
    RunningState: { CANNOT_RUN:'cannot_run', READY_TO_RUN:'ready_to_run', RUNNING:'running' },
    getDetails: () => null, getIsInstalled: () => false, runningState: () => 'cannot_run'
  };
  Object.defineProperty(navigator, 'plugins', {
    get: () => {
      const mk = (name, filename) => ({
        name, filename, description: name, length: 1,
        item: (i) => i === 0 ? { type: 'application/pdf', suffixes: 'pdf', description: name } : null,
        namedItem: () => null, refresh: () => {}
      });
      const arr = [
        mk('Chrome PDF Plugin', 'internal-pdf-viewer'),
        mk('Chrome PDF Viewer', 'mhjfbmdgcfjbbpaeojofohoefgiehjai'),
        mk('Native Client', 'internal-nacl-plugin')
      ];
      arr.item = (i) => arr[i] || null;
      arr.namedItem = (n) => arr.find(p => p.name === n) || null;
      arr.refresh = () => {};
      return arr;
    }
  });
  Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN','zh','en-US','en'] });
  Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
  Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
  Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
  const origQuery = window.navigator.permissions.query;
  window.navigator.permissions.query = (params) =>
    params && params.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission, onchange: null })
      : origQuery(params);
  for (const Ctx of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (!Ctx) continue;
    const orig = Ctx.prototype.getParameter;
    Ctx.prototype.getParameter = function (p) {
      if (p === 37445) return 'Intel Inc.';
      if (p === 37446) return 'Intel Iris OpenGL Engine';
      return orig.call(this, p);
    };
  }
  for (const k of ['__playwright__', '__pwInitScripts', '__driver_evaluate',
                   '__webdriver_evaluate', '__selenium_evaluate']) {
    try { delete window[k]; } catch (e) {}
  }
})();
"""


def _page_is_challenge(page):
    try:
        title = (page.title() or "").lower()
        if any(m in title for m in CF_TITLE_MARKERS):
            return True
        for sel in CF_SELECTORS:
            if page.query_selector(sel):
                return True
    except Exception:
        pass
    return False


def _try_click_turnstile(page):
    try:
        frame = page.frame_locator("iframe[src*='challenges.cloudflare.com']")
        cb = frame.locator("input[type='checkbox'], .ctp-checkbox-label, [role='checkbox']")
        if cb.count() > 0:
            cb.first.click(timeout=4000)
            return True
    except Exception:
        pass
    return False


def _wait_clear(page, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.0
    clicked = False
    while time.monotonic() < deadline:
        if _abort.is_set():
            return False  # 用户点了停止，立刻放弃等待
        if not _page_is_challenge(page):
            return True
        if not clicked:
            clicked = _try_click_turnstile(page)
        page.wait_for_timeout(500)
    return not _page_is_challenge(page)


class BrowserResponse:
    """最小 requests.Response 兼容层，extractors 无需改动即可消费。"""

    def __init__(self, text, status_code=200, url="", headers=None):
        self.text = text or ""
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"
        self.content = self.text.encode("utf-8", "ignore")
        self.status_code = int(status_code)
        self.url = url
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    def iter_content(self, chunk_size=8192):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %d" % self.status_code)


def _proxy_arg():
    p = (_state.get("proxy") or "").strip()
    if not p:
        return None
    if "://" not in p:
        p = "http://" + p
    return {"server": p}


def find_chromium():
    """在 PLAYWRIGHT_BROWSERS_PATH / 默认目录里找可用的 Chromium 可执行文件。

    解决 Playwright 版本与已下载浏览器版本不一致时 launch 报「Executable doesn't exist」。
    """
    import glob
    roots = []
    bp = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if bp and bp != "0":
        roots.append(bp)
    roots.append(os.path.join(app_dir(), "ms-playwright"))
    roots.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright"))
    seen = set()
    for root in roots:
        if not root or root in seen or not os.path.isdir(root):
            continue
        seen.add(root)
        # 优先 headless shell（若以有头模式运行则优先完整 chrome）
        pats = [
            os.path.join(root, "chromium-*", "chrome-*", "chrome.exe"),
            os.path.join(root, "chromium-*", "chrome-win*", "chrome.exe"),
            os.path.join(root, "chromium_headless_shell-*", "chrome-headless-shell-*", "chrome-headless-shell.exe"),
        ]
        for pat in pats:
            cands = sorted(glob.glob(pat), key=lambda p: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", p)], reverse=True)
            if cands:
                return cands[0]
    return None


def _ensure_browsers_path():
    """打包版优先使用 EXE 同目录自带的 ms-playwright，必须在 import 前设置。"""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    local = os.path.join(app_dir(), "ms-playwright")
    if os.path.isdir(local):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = local


# ---------------------------------------------------------------------------
# 后台浏览器 Worker：单个专属线程持有 Playwright + 复用浏览器实例。
#
# 为什么：playwright sync_api 的对象只能在创建它的线程使用，且每次新建 Chromium
# 又慢又会被 CF 当成可疑高频会话限流（并发探测大量 403）。用一个常驻 worker
# 线程串行处理所有绕过请求、复用同一个 browser（每次只 new_context 隔离），
# 既能跨线程安全，又不会因频繁启动浏览器触发风控。
# ---------------------------------------------------------------------------
_worker = {"q": queue.Queue(), "thread": None, "started": False, "lock": threading.Lock()}


def _launch_browser(pw, headless):
    launch_kw = {"headless": bool(headless)}
    px = _proxy_arg()
    if px:
        launch_kw["proxy"] = px
    try:
        return pw.chromium.launch(**launch_kw)
    except Exception:
        exe = find_chromium()
        if not exe:
            raise
        launch_kw["executable_path"] = exe
        return pw.chromium.launch(**launch_kw)


def _worker_loop():
    _ensure_browsers_path()
    if _sync_playwright is None:
        return
    try:
        with _sync_playwright() as pw:
            browsers = {}  # headless(bool) -> browser（复用）
            while True:
                job = _worker["q"].get()
                if job is None:  # 停止哨兵
                    break
                url, kw, result = job
                # 停止信号：队列里剩余任务立刻返回 None，不再开页面
                if _abort.is_set():
                    result["value"] = None
                    result["event"].set()
                    continue
                resp = None
                try:
                    ua = kw.get("ua") or UA_DEFAULT
                    wait_ms = kw.get("wait_ms") or _state["wait_ms"]
                    hl = bool(kw.get("headless", _state["headless"]))
                    allow_headful = kw.get("allow_headful_retry", True)
                    for use_headless in ((hl,) + ((False,) if (hl and allow_headful) else ())):
                        if _abort.is_set():
                            break
                        # 先带已存 Cookie 试；失败再无 Cookie 试（避免污染 Cookie 导致误判挑战）
                        for use_cookies in (True, False):
                            if _abort.is_set():
                                break
                            try:
                                br = browsers.get(use_headless)
                                if br is None or not br.is_connected():
                                    br = _launch_browser(pw, use_headless)
                                    browsers[use_headless] = br
                                ctx = br.new_context(
                                    user_agent=ua, viewport={"width": 1920, "height": 1080},
                                    locale="zh-CN", timezone_id="Asia/Shanghai",
                                )
                                ctx.add_init_script(STEALTH_SCRIPT)
                                if use_cookies:
                                    cookies = load_cookies()
                                    if cookies:
                                        try:
                                            ctx.add_cookies(cookies)
                                        except Exception:
                                            pass
                                page = ctx.new_page()
                                extra = {}
                                if kw.get("referer"):
                                    extra["referer"] = kw["referer"]
                                r = page.goto(url, timeout=20000, wait_until="domcontentloaded", **extra)
                                status = r.status if r else 0
                                html = ""
                                try:
                                    html = page.content()
                                except Exception:
                                    pass
                                if (status in (403, 429, 503) or is_cf_challenge(html, status)
                                        or _page_is_challenge(page)):
                                    if _wait_clear(page, wait_ms):
                                        try:
                                            html = page.content()
                                        except Exception:
                                            pass
                                        status = 200
                                save_cookies(ctx.cookies())
                                try:
                                    ctx.close()
                                except Exception:
                                    pass
                                if html and not is_cf_challenge(html):
                                    resp = BrowserResponse(html, status or 200, url)
                                    break
                            except Exception:
                                continue
                            if resp is not None:
                                break
                        if resp is not None:
                            break
                except Exception:
                    resp = None
                result["value"] = resp
                result["event"].set()
            for br in browsers.values():
                try:
                    br.close()
                except Exception:
                    pass
    except Exception:
        # worker 启动失败：让所有等待者拿到 None
        while True:
            try:
                _, _, result = _worker["q"].get_nowait()
                result["value"] = None
                result["event"].set()
            except queue.Empty:
                break


def _ensure_worker():
    with _worker["lock"]:
        if _worker["started"] and _worker["thread"] and _worker["thread"].is_alive():
            return True
        if _sync_playwright is None:
            return False
        t = threading.Thread(target=_worker_loop, name="cf-bypass-worker", daemon=True)
        _worker["thread"] = t
        _worker["started"] = True
        t.start()
        return True


def close_browser():
    """停止常驻浏览器 worker（程序退出时可调用）。"""
    with _worker["lock"]:
        if _worker["started"] and _worker["thread"] and _worker["thread"].is_alive():
            _worker["q"].put(None)
            _worker["started"] = False
        _worker["thread"] = None


def fetch_html(url, ua=None, referer="", origin="", headless=None,
               wait_ms=None, allow_headful_retry=True) -> Optional[BrowserResponse]:
    """把绕过请求交给后台 worker 线程执行，复用浏览器实例，避免并发新建触发风控。"""
    if _abort.is_set():
        return None
    _ensure_browsers_path()
    if not _ensure_worker():
        return None
    result = {"value": None, "event": threading.Event()}
    _worker["q"].put((url, {
        "ua": ua, "referer": referer, "origin": origin,
        "headless": _state["headless"] if headless is None else bool(headless),
        "wait_ms": wait_ms, "allow_headful_retry": allow_headful_retry,
    }, result))
    # 停止时等待上限缩短：abort 后结果会立刻被 set
    result["event"].wait(timeout=min((wait_ms or _state["wait_ms"]) / 1000.0 + 30, 75))
    return result["value"]
