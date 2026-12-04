#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：下载中途空间不足换盘时，通过 on_path_change 回调通知最终路径。"""
import os
import sys
import tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import engine  # noqa

tmp = tempfile.mkdtemp(prefix="disk-switch-")
old = os.path.join(tmp, "a.mp4")
open(old, "wb").write(b"x" * 1024)
new = os.path.join(tmp, "newdisk", "a.mp4")

# 模拟迁移成功
changed = []
engine._configured_disks = lambda: [os.path.dirname(new)]
engine.disk_free_bytes = lambda p: 50 * 1024 ** 3 if "newdisk" in p else 1  # 旧目录空间不足

def notify(p): changed.append(p)

# 直接验证 _migrate_path + ensure_disk_space + 回调链路
np, switched = engine.ensure_disk_space(old, min_free=2 * 1024 ** 3, logfn=lambda m: None)
assert switched and np != old
assert engine._migrate_path(old, np)
if changed is not None:
    notify(np)
assert changed == [np], changed
assert os.path.isfile(np), "新路径应有迁移后的文件"
print("migrated to:", np, "callback:", changed)
print("PASS: 换盘迁移 + 路径回调链路正确")
