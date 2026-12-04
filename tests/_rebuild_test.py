#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 rebuild 模式：用完整列表覆盖半截旧库，并继承已下载状态。"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import indexer  # noqa
from indexer import build_or_update_index, load_index  # noqa

# 把索引目录指向临时目录，避免污染真实数据
tmpdir = tempfile.mkdtemp(prefix="rebuild-test-")
indexer.index_dir = lambda: tmpdir
indexer._index_path = lambda iid: os.path.join(tmpdir, indexer.safe_name(iid, 90) + ".json")

import builtins
# 伪造 collect_listing_items：第一次返回 5 条（半截），第二次返回 12 条（完整）
state = {"call": 0}
fake_items = []
def fake_collect(url, rule, max_pages=0, logfn=None, cancel_event=None, progress_fn=None):
    state["call"] += 1
    n = 5 if state["call"] == 1 else 12
    return "测试演员", [
        {"page_url": "https://missav.ai/v%d" % i, "title": "v%d" % i,
         "media_url": "", "date": "2024-01-01", "year": "2024"}
        for i in range(n)
    ]
indexer.collect_listing_items = fake_collect

URL = "https://missav.ai/dm1/actresses/test"
# 第一次建半截库
d1, a1 = build_or_update_index(URL, actor_name="测试演员")
print("build#1: items=%d added=%d" % (len(d1["items"]), a1))
assert len(d1["items"]) == 5

# 模拟已下载前 2 条
d1["items"][0]["status"] = "ok"
d1["items"][0]["local_path"] = r"E:\videos\a.mp4"
d1["items"][1]["status"] = "skip"
indexer.save_index(d1)

# rebuild 模式重建为 12 条
d2, a2 = build_or_update_index(URL, actor_name="测试演员", rebuild=True)
print("rebuild: total=%d added=%d id=%s" % (len(d2["items"]), a2, d2["id"]))
assert len(d2["items"]) == 12, "重建后应为完整 12 条"
assert d2["items"][0]["status"] == "ok" and d2["items"][0]["local_path"] == r"E:\videos\a.mp4", "应继承下载状态"
assert d2["items"][1]["status"] == "skip", "应继承 skip 状态"
assert a2 == 7, "新增应为 12-5=7，实际 %d" % a2

# 增量模式（update）应只补不减：若新抓 3 条，旧库 12 条保持
state["call"] = 2
def fake_collect3(url, rule, **kw):
    return "测试演员", [
        {"page_url": "https://missav.ai/v%d" % i, "title": "v%d" % i} for i in range(3)
    ]
indexer.collect_listing_items = fake_collect3
d3, a3 = build_or_update_index(URL, actor_name="测试演员", rebuild=False)
print("incremental update: total=%d added=%d" % (len(d3["items"]), a3))
assert len(d3["items"]) == 12, "增量更新不应删旧条目"

print("PASS: rebuild 覆盖 + 状态继承 + 增量不删 均正确")
