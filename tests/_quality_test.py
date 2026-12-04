#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证三档画质 low/mid/high 的选流位置与回落顺序。"""
import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine import quality_rank, quality_order  # noqa

assert quality_rank("low") == 0
assert quality_rank("mid") == 1
assert quality_rank("high") == 2
assert quality_rank("unknown") == 0

# 4 个候选：low 取最低、mid 取中间偏上、high 取最高
assert quality_order(4, "low")[0] == 0
assert quality_order(4, "mid")[0] == 2
assert quality_order(4, "high")[0] == 3
# 3 个候选
assert quality_order(3, "mid")[0] == 1
# 2 个候选：mid 取较高那个
assert quality_order(2, "mid")[0] == 1
# 回落顺序：目标档优先，随后向低、向高，全部覆盖且不重复
o = quality_order(4, "mid")
assert o[0] == 2 and len(o) == 4 and set(o) == {0, 1, 2, 3}, o
o = quality_order(4, "high")
assert o == [3, 2, 1, 0], o
# 单候选
assert quality_order(1, "high") == [0]

# 前端三按钮
html = open(os.path.join(ROOT, "web_ui.html"), encoding="utf-8").read()
assert html.count('data-q="mid"') == 2, "下载页与索引页都应有 Mid 按钮"
assert "setQuality('mid')" in html

print("PASS: 三档画质选流与回落正确")
