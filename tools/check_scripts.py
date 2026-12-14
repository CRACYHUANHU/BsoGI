"""批处理/启动脚本的体检：确保 .bat 用 CRLF、不留 BOM。

`cmd.exe` 对行尾极其挑剔：
- LF 换行 → 会把两行拼成一条怪命令（实测报 `'xt" (' is not recognized`）
- UTF-8 BOM → 第一行会被当成 `﻿@echo off` 执行失败

Windows 上的 .bat 必须是 **CRLF、无 BOM**。

用法::

    python tools/check_scripts.py
"""
from __future__ import annotations

import argparse
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check_bat(path: str) -> list[str]:
    """返回问题列表，空表示没问题。"""
    problems = []
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path)

    if data.startswith(b"\xef\xbb\xbf"):
        problems.append(f"{name}: 有 UTF-8 BOM（cmd 会把 BOM 当成命令的一部分）")

    crlf = data.count(b"\r\n")
    lf_total = data.count(b"\n")
    lone_lf = lf_total - crlf
    if lone_lf > 0:
        problems.append(f"{name}: 有 {lone_lf} 个 LF 换行（必须全部是 CRLF）")

    if not data.strip():
        problems.append(f"{name}: 空文件")

    text = data.decode("utf-8", errors="replace")
    if "%*" not in text and "%~1" not in text:
        problems.append(f"{name}: 没看到参数转发（%* 或 %~1），命令行参数会被丢掉")
    return problems


def fix_bat(path: str) -> None:
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    with open(path, "wb") as f:
        f.write(data)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("check-scripts", description="检查/修复批处理文件格式")
    ap.add_argument("--fix", action="store_true", help="自动修复（去 BOM、转 CRLF）")
    args = ap.parse_args(argv)

    bats = glob.glob(os.path.join(ROOT, "**", "*.bat"), recursive=True)
    bats += glob.glob(os.path.join(ROOT, "**", "*.cmd"), recursive=True)
    bats = [b for b in bats if "_wheels" not in b]

    if not bats:
        print("没找到任何 .bat / .cmd 文件。")
        return 0

    print(f"检查 {len(bats)} 个批处理文件")
    total = 0
    for b in sorted(bats):
        problems = check_bat(b)
        if not problems:
            print(f"  ok    {os.path.basename(b)}")
            continue
        total += len(problems)
        for p in problems:
            print(f"  FAIL  {p}")
        if args.fix:
            fix_bat(b)
            after = check_bat(b)
            print(f"        修复后: {'仍有问题' if after else '已修复'}")

    if total and not args.fix:
        print(f"\n{total} 个问题。加 --fix 自动修复。")
        return 1
    print("\n全部正常。" if not total else "\n已修复。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
