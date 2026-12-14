"""依赖准备：在能连外网的机器上打包，在连不上的机器上离线装。

本机实测到的情况：pypi 经代理时速度只有 1~10 KB/s，opencv 的 40MB wheel 下不动。
所以提供两条路：

1. **在线**（``--fetch``）：把 wheel 逐一下到 ``_wheels/``，支持断点续传；
2. **离线**（``--install``）：只从 ``_wheels/`` 装，不联网。

用法::

    python tools/deps.py --fetch      # 下载（可反复跑，会跳过已下载完整的）
    python tools/deps.py --install    # 离线安装
    python tools/deps.py --check      # 只检查缺什么

依赖分级：
- **核心**：numpy、opencv-python-headless、pyyaml —— 没有就跑不起来
- **推荐**：psutil（进程检测）、mss（抓图兜底）、dxcam（后台抓图）
- **可选**：vgamepad（手柄后端）、onnxruntime + 模型（OCR）、pywin32（部分功能）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WHEEL_DIR = os.path.join(ROOT, "_wheels")
REQ_FILE = os.path.join(ROOT, "requirements.txt")

MIRRORS = [
    "https://mirrors.aliyun.com/pypi/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://pypi.org/simple",
]

CORE = ["numpy", "opencv-python-headless", "pyyaml"]
RECOMMENDED = ["psutil", "mss", "dxcam", "onnxruntime"]
OPTIONAL = ["pynput", "vgamepad", "pywin32"]

# 允许的版本：太老的 opencv 在 numpy 2.x 下会崩
PINS = {
    "numpy": ">=1.26,<3",
    "opencv-python-headless": ">=4.9",
}


def _py_tag() -> str:
    return f"cp{sys.version_info.major}{sys.version_info.minor}"


def _index_url(mirror: str, pkg: str) -> str:
    return f"{mirror}/{pkg}/"


def _fetch_index(mirror: str, pkg: str, timeout: float = 20) -> str:
    req = urllib.request.Request(_index_url(mirror, pkg), headers={"User-Agent": "BsoGI-deps"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def _pick_wheel(html: str, pkg: str, mirror: str) -> tuple[str, str] | None:
    """从 index 页面挑一个当前 Python 能用的 win_amd64 wheel。"""
    tag = _py_tag()
    links = re.findall(r'href="([^"#]+)(?:#([^"]*))?"', html)
    cands = []
    for href, frag in links:
        if not href.endswith(".whl"):
            continue
        name = href.rsplit("/", 1)[-1]
        low = name.lower()
        if "win_amd64" not in low:
            continue
        if "musllinux" in low:
            continue
        # 版本 tag 匹配：cp312 或 abi3（abi3 向下兼容到 cp37）
        if tag not in low and "abi3" not in low and "py3-none" not in low:
            continue
        cands.append((href, name, frag or ""))
    if not cands:
        return None
    # 粗略认为文件名字典序后面的是新版；交给 pip 校验更稳
    cands.sort(key=lambda c: c[1])
    href, name, frag = cands[-1]
    if href.startswith("../../"):
        href = mirror.split("/simple")[0] + "/pypi/" + href[6:]
    elif href.startswith("/"):
        href = "https://mirrors.aliyun.com" + href
    return href, name


def _download(url: str, dest: str, timeout: float = 30, chunk: int = 1 << 20) -> bool:
    """断点续传下载。返回 True 表示完整。"""
    tmp = dest + ".part"
    pos = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    headers = {"User-Agent": "BsoGI-deps"}
    if pos:
        headers["Range"] = f"bytes={pos}-"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            total = r.headers.get("Content-Length")
            total = int(total) + pos if total else 0
            mode = "ab" if pos else "wb"
            with open(tmp, mode) as f:
                got = pos
                t0 = time.time()
                while True:
                    buf = r.read(chunk)
                    if not buf:
                        break
                    f.write(buf)
                    got += len(buf)
                    elapsed = time.time() - t0
                    if elapsed > 2:
                        speed = (got - pos) / elapsed / 1024
                        pct = f"{got * 100 // total}%" if total else "?"
                        print(f"\r    {os.path.basename(dest)}  {got // 1024}KB / "
                              f"{total // 1024 if total else '?'}KB  ({pct})  {speed:.0f}KB/s",
                              end="", flush=True)
                        t0 = time.time()
                        pos_ = got
                        pos = pos_
        print()
        if total and os.path.getsize(tmp) < total:
            return False
        os.replace(tmp, dest)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"\n    下载中断: {e}（已保留分片，重跑会续传）")
        return False


def cmd_fetch(args: argparse.Namespace) -> int:
    os.makedirs(WHEEL_DIR, exist_ok=True)
    pkgs = CORE + (RECOMMENDED if not args.core_only else []) + (OPTIONAL if args.all else [])
    print(f"目标目录: {WHEEL_DIR}")
    print(f"需要: {', '.join(pkgs)}\n")
    ok, fail = 0, []
    for pkg in pkgs:
        base = re.split(r"[<>=!~]", pkg)[0]
        have = [f for f in os.listdir(WHEEL_DIR)
                if f.startswith(base.replace("-", "_")) and f.endswith(".whl")]
        if have:
            print(f"  [跳过] {pkg} 已有 {have[0]}")
            ok += 1
            continue
        picked = None
        for mirror in MIRRORS:
            for attempt in range(2):
                try:
                    html = _fetch_index(mirror, base)
                    picked = _pick_wheel(html, base, mirror)
                    if picked:
                        break
                except Exception as e:  # noqa: BLE001
                    print(f"  [索引失败] {mirror} {e}")
                    time.sleep(1)
            if picked:
                break
        if not picked:
            fail.append(pkg)
            print(f"  [失败] {pkg} 没有可用 wheel")
            continue
        url, name = picked
        print(f"  [下载] {pkg} -> {name}")
        if _download(url, os.path.join(WHEEL_DIR, name), timeout=args.timeout):
            ok += 1
        else:
            fail.append(pkg)
    print(f"\n完成 {ok}/{len(pkgs)}")
    if fail:
        print("失败:", ", ".join(fail))
        return 1
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    wheels = [os.path.join(WHEEL_DIR, f) for f in os.listdir(WHEEL_DIR)] if os.path.isdir(WHEEL_DIR) else []
    wheels = [w for w in wheels if w.endswith(".whl")]
    if not wheels:
        print(f"{WHEEL_DIR} 里没有 wheel，先跑 --fetch 或手工拷进去")
        return 1
    cmd = [sys.executable, "-m", "pip", "install", "--no-index", "--find-links", WHEEL_DIR] + wheels
    if args.force:
        cmd.insert(3, "--force-reinstall")
    print("运行:", " ".join(cmd))
    return subprocess.call(cmd)


def cmd_check(args: argparse.Namespace) -> int:
    missing_core, missing_rec = [], []
    for pkg in CORE:
        mod = {"opencv-python-headless": "cv2", "pyyaml": "yaml"}.get(pkg, pkg)
        try:
            __import__(mod)
        except ImportError:
            missing_core.append(pkg)
    for pkg in RECOMMENDED:
        try:
            __import__(pkg)
        except ImportError:
            missing_rec.append(pkg)
    print(f"核心依赖: {'齐全' if not missing_core else '缺 ' + ', '.join(missing_core)}")
    print(f"推荐依赖: {'齐全' if not missing_rec else '缺 ' + ', '.join(missing_rec)}")
    have_wheels = os.listdir(WHEEL_DIR) if os.path.isdir(WHEEL_DIR) else []
    print(f"本地 wheel: {len(have_wheels)} 个在 {WHEEL_DIR}")
    return 0 if not missing_core else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("BsoGI-deps", description="依赖下载与离线安装")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fetch", action="store_true", help="下载 wheel 到 _wheels/")
    g.add_argument("--install", action="store_true", help="从 _wheels/ 离线安装")
    g.add_argument("--check", action="store_true", help="检查依赖是否齐全")
    ap.add_argument("--core-only", action="store_true", help="只下核心依赖")
    ap.add_argument("--all", action="store_true", help="连可选依赖一起下")
    ap.add_argument("--timeout", type=float, default=30.0, help="单次网络超时秒")
    ap.add_argument("--force", action="store_true", help="安装时强制重装")
    args = ap.parse_args(argv)
    if args.fetch:
        return cmd_fetch(args)
    if args.install:
        return cmd_install(args)
    return cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
