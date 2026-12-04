#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证预热：并发解析缺直链条目并缓存回索引；已缓存/已下载条目跳过；不碰下载状态。"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import indexer  # noqa
from indexer import save_index, load_index, warm_index_media  # noqa

tmpdir = tempfile.mkdtemp(prefix="warm-test-")
indexer.index_dir = lambda: tmpdir
indexer._index_path = lambda iid: os.path.join(tmpdir, indexer.safe_name(iid, 90) + ".json")

# 构造 3 条：1 缺直链(pending)、1 已有直链(pending)、1 已下载(缺直链)
data = {
    "id": "warm_test", "actor": "测试", "site": "missav", "source_url": "https://missav.ai/dm1/actresses/x",
    "items": [
        {"page_url": "https://missav.ai/a", "title": "a", "media_url": "", "status": "pending"},
        {"page_url": "https://missav.ai/b", "title": "b", "media_url": "https://cdn/b.m3u8",
         "media_quality": "low", "status": "pending"},
        {"page_url": "https://missav.ai/c", "title": "c", "media_url": "", "status": "ok",
         "local_path": r"E:\videos\c.mp4"},
        {"page_url": "https://missav.ai/d", "title": "d", "media_url": "", "status": "pending"},
    ],
}
save_index(data)

calls = []
def fake_resolve(page_url, rule, logfn=None, quality="low"):
    calls.append(page_url)
    return {"media_url": "https://cdn/%s.m3u8" % page_url.rsplit("/", 1)[-1],
            "title": "resolved", "date": "2024-05-01", "quality_label": "360p"}
indexer.resolve_single = fake_resolve

ok, fail, total = warm_index_media("warm_test", quality="low", max_workers=2)
print("warm: ok=%d fail=%d total=%d" % (ok, fail, total))
print("resolve calls:", calls)
assert total == 2, "应有 2 条待预热（a、d），b已缓存 c已下载，实际 %d" % total
assert ok == 2 and fail == 0
assert set(calls) == {"https://missav.ai/a", "https://missav.ai/d"}, calls

d = load_index("warm_test")
by = {it["page_url"]: it for it in d["items"]}
assert by["https://missav.ai/a"]["media_url"] == "https://cdn/a.m3u8"
assert by["https://missav.ai/a"]["media_quality"] == "low"
assert by["https://missav.ai/a"]["quality_label"] == "360p"
assert by["https://missav.ai/a"]["year"] == "2024"
assert by["https://missav.ai/b"]["media_url"] == "https://cdn/b.m3u8"  # 原样保留
assert by["https://missav.ai/c"]["status"] == "ok" and by["https://missav.ai/c"]["local_path"]  # 下载状态不变
assert by["https://missav.ai/c"]["media_url"] == ""  # 已下载条目未被预热

print("PASS: 预热缓存回填 + 跳过已缓存/已下载 + 不碰下载状态")
