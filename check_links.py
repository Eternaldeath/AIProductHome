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


def clean_url(url: str) -> str:
    """清理提取出的 URL，去除尾部无效标点等"""
    url = url.strip()
    # 去除尾部可能被误捕获的标点符号
    while url and url[-1] in TRAIL:
        url = url[:-1]
    return url


# ---------------- 工具函数 ----------------

def extract_links(readme_path: Path):
    """从 README.md 提取所有 http/https 链接（保留原始行为，用于 --all 模式）"""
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


def extract_product_links(readme_path: Path):
    """
    只提取"精选推荐"章节往下，表头第一列为"产品名称"的表格中，第一列的产品链接。

    规则：
    1. 从行首为 # 🏅 精选推荐 或 # 精选推荐 的标题行开始往后扫描
    2. 只处理 Markdown 表格行（以 | 开头和结尾）
    3. 跳过表头分隔行（如 | ------- | :------: | --- |）
    4. 只有当表格表头第一列包含"产品名称"时，才提取该表格第一列的 [文本](url) 链接
    5. 其他表格（如资源分类、GPTs 等非产品名称列）不提取
    """
    content = readme_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    start_idx = None
    for i, line in enumerate(lines):
        if line.strip().startswith("# 🏅 精选推荐") or line.strip() == "# 精选推荐":
            start_idx = i
            break

    if start_idx is None:
        return []

    links = []
    table_row_re = re.compile(r"^\s*\|.*\|\s*$")
    sep_row_re = re.compile(r"^\s*\|[\s\-:|]+\|\s*$")
    link_re = re.compile(r"\[([^\]]*)\]\((https?://[^\s)]+)\)")
    header_re = re.compile(r"\b产品名称\b")

    in_product_table = False

    for i in range(start_idx, len(lines)):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("# ") and not stripped.startswith("## ") and not stripped.startswith("### "):
            in_product_table = False

        if not table_row_re.match(stripped):
            continue
        if sep_row_re.match(stripped):
            continue

        parts = stripped.split("|")
        if len(parts) < 2:
            continue

        first_col = parts[1].strip()

        if header_re.search(first_col):
            in_product_table = True
            continue

        if in_product_table:
            for m in link_re.finditer(first_col):
                url = clean_url(m.group(2))
                line_no = i + 1
                if not any(u == url and ln == line_no for u, ln, _ in links):
                    links.append((url, line_no, line.strip()[:200]))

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


def main():
    parser = argparse.ArgumentParser(
        description="检测 README.md 中失效的产品链接"
    )
    parser.add_argument(
        "readme", nargs="?", default="README.md",
        help="要检查的 Markdown 文件路径 (默认: README.md)"
    )
    parser.add_argument(
        "-c", "--concurrency", type=int, default=20,
        help="并发线程数 (默认: 20)"
    )
    parser.add_argument(
        "-t", "--timeout", type=int, default=10,
        help="单个请求超时秒数 (默认: 10)"
    )
    parser.add_argument(
        "-r", "--retries", type=int, default=2,
        help="失败重试次数 (默认: 2)"
    )
    parser.add_argument(
        "--json", metavar="FILE",
        help="将详细结果导出为 JSON 文件"
    )
    parser.add_argument(
        "--md", metavar="FILE",
        help="将报告导出为 Markdown 文件"
    )
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="排除包含该关键词的 URL (可多次指定)"
    )
    parser.add_argument(
        "--all", action="store_true",
        help="检查所有链接，而不仅限于产品链接"
    )
    args = parser.parse_args()

    readme_path = Path(args.readme)
    if not readme_path.exists():
        print(f"错误: 找不到文件 {readme_path}", file=sys.stderr)
        sys.exit(2)

    # 提取链接
    if args.all:
        links = extract_links(readme_path)
        print(f"从 {readme_path} 提取到 {len(links)} 个链接 (全部模式)")
    else:
        links = extract_product_links(readme_path)
        print(f"从 {readme_path} 精选推荐部分提取到 {len(links)} 个产品链接")

    # 应用排除规则
    checked_links = []
    for url, line_no, line_text in links:
        if should_exclude(url, args.exclude):
            print(f"  [跳过] {url} (第 {line_no} 行)")
            continue
        checked_links.append((url, line_no, line_text))

    print(f"实际检查 {len(checked_links)} 个链接\n")

    # 并发检查
    results = []
    with cf.ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        future_to_info = {
            executor.submit(check_url, url, args.timeout, args.retries, DEFAULT_UA): (url, line_no, line_text)
            for url, line_no, line_text in checked_links
        }
        for future in cf.as_completed(future_to_info):
            url, line_no, line_text = future_to_info[future]
            result = future.result()
            result["line"] = line_no
            result["line_text"] = line_text
            results.append(result)

    # 按行号排序，便于阅读
    results.sort(key=lambda r: r["line"])

    # 统计
    total = len(results)
    valid = sum(1 for r in results if r["status"] == "valid")
    invalid = sum(1 for r in results if r["status"] == "invalid")
    timeout_cnt = sum(1 for r in results if r["status"] == "timeout")
    error_cnt = sum(1 for r in results if r["status"] == "error")

    # 控制台输出
    print("=" * 60)
    print(
        f"检查完成: 总计 {total}, 有效 {valid}, 无效 {invalid}, "
        f"超时 {timeout_cnt}, 错误 {error_cnt}"
    )
    print("=" * 60)

    failed = [r for r in results if r["status"] != "valid"]
    if failed:
        print("\n失效链接详情:")
        for r in failed:
            print(f"  第 {r['line']} 行 [{r['status']}] {r['url']}")
            if r.get("error"):
                print(f"         错误: {r['error']}")
            if r.get("http_status"):
                print(f"         HTTP 状态: {r['http_status']}")
            if r.get("final_url"):
                print(f"         重定向至: {r['final_url']}")
            print(f"         来源: {r['line_text']}")

    # 导出 JSON
    if args.json:
        report = {
            "file": str(readme_path),
            "checked_at": datetime.now().isoformat(),
            "summary": {
                "total": total, "valid": valid, "invalid": invalid,
                "timeout": timeout_cnt, "error": error_cnt,
            },
            "results": results,
        }
        Path(args.json).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON 报告已导出: {args.json}")

    # 导出 Markdown
    if args.md:
        lines_md = [
            f"# 链接检查报告 - {readme_path}",
            f"检查时间: {datetime.now().isoformat()}",
            "",
            "## 汇总",
            f"- 总计: {total}",
            f"- 有效: {valid}",
            f"- 无效: {invalid}",
            f"- 超时: {timeout_cnt}",
            f"- 错误: {error_cnt}",
            "",
            "## 失效链接",
        ]
        if failed:
            lines_md.append("| 行号 | 状态 | URL | 错误信息 | 来源 |")
            lines_md.append("|------|------|-----|----------|------|")
            for r in failed:
                lines_md.append(
                    f"| {r['line']} | {r['status']} | {r['url']} | "
                    f"{r.get('error', '-')} | {r['line_text']} |"
                )
        else:
            lines_md.append("无失效链接。")
        Path(args.md).write_text("\n".join(lines_md), encoding="utf-8")
        print(f"Markdown 报告已导出: {args.md}")

    # 退出码：存在失效/超时/错误链接时返回 1
    if invalid > 0 or timeout_cnt > 0 or error_cnt > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()