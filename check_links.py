#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_links.py - 自动检测 README.md 中失效的产品链接

功能:
  1. 提取 Markdown 文件中所有 http/https 链接
  2. 多线程并发检测 (状态码 / 重定向 / 超时 / 网络错误), 失败自动重试
  3. 输出控制台汇总, 可导出 JSON / Markdown 报告
  4. 存在失效链接时退出码为 1, 方便接入 CI / GitHub Actions

用法:
  python check_links.py
  python check_links.py -c 30 -t 15 -r 2
  python check_links.py --json report.json --md link_report.md
  python check_links.py --exclude github.com --exclude shields.io
"""

import argparse
import concurrent.futures as cf
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

# ---------------- 常量 ----------------
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 LinkChecker/1.0"
)
TRAIL = ".,;:!?)\"'"


# ---------------- 工具函数 ----------------

def extract_links(readme_path: Path):
    """从 README.md 提取所有链接"""
    content = readme_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    patterns = [
        re.compile(r"\[[^\]]*\]\((https?://[^\s)]+)\)"),
        re.compile(r"<(https?://[^>]+)>"),
        re.compile(r'href=["\'](https?://[^"\']+)["\']'),
        re.compile(r"(?<!\[)(?<!\()(?<!\{)\b(https?://[^\s)\]]+)"),
    ]

    links = []
    for i, line in enumerate(lines, 1):
        for pat in patterns:
            for m in pat.finditer(line):
                url = clean_url(m.group(1))
                if not any(u == url and ln == i for u, ln, _ in links):
                    links.append((url, i, line.strip()[:200]))
    return links


def should_exclude(url: str, exclude_keywords) -> bool:
    """判断是否跳过该 URL"""
    u = url.lower()
    for kw in exclude_keywords:
        if kw.lower() in u:
            return True
    return False


def check_url(url: str, timeout: int, retries: int, user_agent: str):
    """发起 HTTP 请求检查链接"""
    headers = {"User-Agent": user_agent}
    req = urllib.request.Request(url, headers=headers, method="HEAD")

    last_err = None
    for attempt in range(retries + 1):
        start = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                elapsed = int((time.time() - start) * 1000)
                final_url = resp.geturl()
                code = resp.status

                if 200 <= code < 400:
                    status = "valid"
                    err = None
                elif code == 404:
                    status = "invalid"
                    err = "404 Not Found"
                elif code == 403:
                    status = "invalid"
                    err = "403 Forbidden"
                elif 400 <= code < 500:
                    status = "invalid"
                    err = f"HTTP {code} Client Error"
                else:  # 5xx
                    status = "invalid"
                    err = f"HTTP {code} Server Error"

                return {
                    "url": url,
                    "status": status,
                    "http_status": code,
                    "final_url": final_url if final_url != url else None,
                    "error": err,
                    "elapsed_ms": elapsed,
                }

        except urllib.error.HTTPError as e:
            elapsed = int((time.time() - start) * 1000)
            last_err = f"HTTP {e.code}: {e.reason}"
            return {
                "url": url,
                "status": "invalid",
                "http_status": e.code,
                "final_url": None,
                "error": last_err,
                "elapsed_ms": elapsed,
            }

        except (urllib.error.URLError, socket.timeout, socket.gaierror) as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt == retries:
                return {
                    "url": url,
                    "status": "timeout" if isinstance(e, socket.timeout) else "error",
                    "http_status": None,
                    "final_url": None,
                    "error": last_err,
                    "elapsed_ms": int((time.time() - start) * 1000),
                }

        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt == retries:
                return {
                    "url": url,
                    "status": "error",
                    "http_status": None,
                    "final_url": None,
                    "error": last_err,
                    "elapsed_ms": int((time.time() - start) * 1000),
                }

        time.sleep(0.5 * (attempt + 1))

    return {
        "url": url,
        "status": "error",
        "http_status": None,
        "final_url": None,
        "error": last_err or "Max retries exceeded",
        "elapsed_ms": 0,
    }
if __name__ == "__main__":
    main()