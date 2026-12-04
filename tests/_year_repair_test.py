#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：真实日期优先修正年份（2026 视频不再被标 2021）。"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import indexer  # noqa
from indexer import save_index, load_index, fill_index_dates  # noqa

tmpdir = tempfile.mkdtemp(prefix="year-repair-")
indexer.index_dir = lambda: tmpdir
indexer._index_path = lambda iid: os.path.join(tmpdir, indexer.safe_name(iid, 90) + ".json")

data = {
    "id": "repair_test", "actor": "测试", "site": "porntrex", "source_url": "https://www.porntrex.com/models/x",
    "items": [
        {"page_url": "https://www.porntrex.com/video/1", "title": "a", "year": "2021", "date": "2026-06-08", "status": "ok"},
        {"page_url": "https://www.porntrex.com/video/2", "title": "b", "year": "2021", "date": "2025-03-01", "status": "pending"},
        {"page_url": "https://www.porntrex.com/video/3", "title": "c", "year": "2020", "date": "2020-01-01", "status": "pending"},
    ],
}
save_index(data)
logs = []
fill_index_dates("repair_test", logfn=lambda m: logs.append(str(m)))
d = load_index("repair_test")
by = {i["page_url"]: i for i in d["items"]}
print("a year:", by["https://www.porntrex.com/video/1"]["year"])
print("b year:", by["https://www.porntrex.com/video/2"]["year"])
print("repair log:", [l for l in logs if "校正" in l])
assert by["https://www.porntrex.com/video/1"]["year"] == "2026", "真实日期应修正 2021->2026"
assert by["https://www.porntrex.com/video/2"]["year"] == "2025", "真实日期应修正 2021->2025"
assert by["https://www.porntrex.com/video/3"]["year"] == "2020"
assert any("修正 2 条" in l for l in logs), "应报告修正了 2 条"
print("PASS: 存量年份按真实日期校正")
