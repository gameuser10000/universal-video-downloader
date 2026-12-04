#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证：_date_from 不再把截图文件名里的日期误当成发布日期。"""
import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from extractors import _date_from  # noqa

# 模拟 KVS 详情页：真实发布时间是 "5 years ago"，但页面混有截图文件名日期
fake_html = '''
<div class="block-details"><div class="item"><span><i class="fa fa-calendar"></i>
<em class="badge">5 years ago</em></span></div></div>
<img class="thumb" data-src="//cdn/contents/Screenshot 2026-06-08 102411.png">
<div class="copyright">2026 porntrex.com</div>
'''
assert _date_from(fake_html) == "", "不应从截图文件名提取日期，实际 %r" % _date_from(fake_html)

# 有明确语义的发布日期仍应提取
real_html = '<meta property="og:video:release_date" content="2021-03-15">'
assert _date_from(real_html) == "2021-03-15"
real_html2 = '发行日期: <time datetime="2020-11-02">2020-11-02</time>'
assert _date_from(real_html2) == "2020-11-02"
print("PASS: 截图文件名不再误判，真实日期标记正常提取")
