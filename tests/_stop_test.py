#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：abort 让等待中的 challenge 循环与队列任务立刻退出。"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cf_bypass as cb

# 1) abort 让 _wait_clear 立刻返回
class FakePage:
    def __init__(self): pass
cb._page_is_challenge = lambda p: True  # 假装一直在 challenge
cb._try_click_turnstile = lambda p: False
cb.abort()
t0 = time.time()
result = cb._wait_clear(FakePage(), 30000)
elapsed = time.time() - t0
print("_wait_clear with abort: result=%s elapsed=%.2fs" % (result, elapsed))
assert result is False and elapsed < 2, "abort 应让等待立刻退出"
cb.reset_abort()

# 2) abort 后 fetch_html 直接返回 None（不入队）
cb.abort()
t0 = time.time()
r = cb.fetch_html("https://example.com")
print("fetch_html with abort: result=%r elapsed=%.2fs" % (r, time.time() - t0))
assert r is None
cb.reset_abort()
cb.close_browser()
print("PASS: 停止信号即时生效")
