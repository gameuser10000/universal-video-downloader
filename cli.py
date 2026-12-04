#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口：python cli.py <网址> [选项]"""
import argparse
import sys

from core import run
from engine import VIDEOS_ROOT
from registry import normalize_url


def main():
    ap = argparse.ArgumentParser(description="通用视频下载器 - 粘贴网址自动匹配脚本")
    ap.add_argument("url", nargs="?", help="视频页/列表页/演员页/直链网址")
    ap.add_argument("--pages", type=int, default=1, help="列表页数（默认1）")
    ap.add_argument("--workers", type=int, default=32, help="m3u8 分片并发数（默认32）")
    ap.add_argument("--quality", choices=["low", "mid", "high"], default="low", help="码率选择：low/mid/high（默认 low）")
    ap.add_argument("--outdir", default=VIDEOS_ROOT, help="输出根目录")
    ap.add_argument("--probe", action="store_true", help="只解析不下载")
    ap.add_argument("--browser", choices=["auto", "force", "off"], default=None,
                    help="Cloudflare/反爬绕过: auto=拦截时启用(默认), force=全部走浏览器, off=关闭")
    a = ap.parse_args()
    if not a.url:
        ap.print_help()
        return
    url = normalize_url(a.url)
    run(url, pages=a.pages, seg_workers=a.workers, quality=a.quality,
        outdir=a.outdir, probe=a.probe, browser=a.browser)


if __name__ == "__main__":
    main()
