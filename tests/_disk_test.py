#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：磁盘空间不足时自动换盘并保持目录结构。"""
import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import engine  # noqa

logs = []
def logfn(m): logs.append(str(m))

# 模拟：C 盘剩余 100MB，D 盘剩余 50GB
def fake_free(path):
    root = os.path.splitdrive(path)[0].upper()
    return {"C:": 100 * 1024 ** 2, "D:": 50 * 1024 ** 3, "E:": 30 * 1024 ** 3}.get(root, 0)
engine.disk_free_bytes = fake_free
engine._configured_disks = lambda: ["C:\\", "D:\\", "E:\\"]

p, switched = engine.ensure_disk_space(r"C:\Users\me\videos\missav\a.mp4", min_free=2 * 1024 ** 3, logfn=logfn)
print("path:", p, "switched:", switched)
assert switched is True
assert p.lower().startswith("d:\\"), p
assert p.endswith(os.path.join("videos", "missav", "a.mp4")), p
assert any("自动换盘" in x for x in logs), logs

# 空间充足时不换
p2, s2 = engine.ensure_disk_space(r"D:\videos\x.mp4", min_free=2 * 1024 ** 3)
assert s2 is False and p2.endswith("x.mp4")

# 全部不足时保持原路径
engine._configured_disks = lambda: ["C:\\"]
p3, s3 = engine.ensure_disk_space(r"C:\videos\x.mp4", min_free=2 * 1024 ** 3)
assert s3 is False and p3.startswith("C:\\")

print("PASS: 自动换盘 + 保持目录结构 + 充足不换")
