"""列出本机可能有效的 Python 解释器，并检查哪个能跑本项目。

这台机器上 Python 不止一个：
- `E:\\Python\\python.exe`（3.12.7，pip 有、包不全）
- 其他发行版 / venv

本脚本挨个试 `import cv2`，把有 opencv 的那个报出来，
并生成 `_python.txt`（start.bat 会读它）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "_python.txt")

PROBE = (
    "import sys,json\n"
    "r={'exe':sys.executable,'ver':sys.version.split()[0]}\n"
    "for m in ('cv2','numpy','yaml','psutil','mss','dxcam','vgamepad'):\n"
    "    try:\n"
    "        __import__(m); r[m]=True\n"
    "    except Exception:\n"
    "        r[m]=False\n"
    "print(json.dumps(r))\n"
)


def candidates() -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def add(p: str | None):
        if not p:
            return
        p = os.path.abspath(p)
        if p.lower() in seen or not os.path.exists(p):
            return
        seen.add(p.lower())
        out.append(p)

    add(sys.executable)
    for name in ("python.exe", "python3.exe"):
        add(shutil.which(name))
    launcher = shutil.which("py")
    if launcher:
        try:
            out_txt = subprocess.run([launcher, "-0p"], capture_output=True, text=True, timeout=8)
            for line in (out_txt.stdout or "").splitlines():
                for tok in line.replace("\t", " ").split():
                    if tok.lower().endswith("python.exe"):
                        add(tok)
        except Exception:  # noqa: BLE001
            pass

    # ① 常见的 Python 安装位置
    bases = (
        os.environ.get("LOCALAPPDATA", "") and
        os.path.join(os.environ["LOCALAPPDATA"], "Programs", "Python"),
        os.environ.get("PROGRAMFILES", "") and os.path.join(os.environ["PROGRAMFILES"], "Python"),
        os.environ.get("PROGRAMFILES(X86)", "") and
        os.path.join(os.environ["PROGRAMFILES(x86)"], "Python"),
        r"E:\Python", r"D:\Python", r"F:\Python", r"C:\Python312", r"C:\Python311", r"C:\Python310",
        os.path.join(ROOT, ".venv", "Scripts"),
    )
    for base in bases:
        if not base or not os.path.isdir(base):
            continue
        # 直接在 base 下找
        for name in ("python.exe",):
            add(os.path.join(base, name))
        # 一层子目录（Python312 / 3.12 之类）
        try:
            for sub in os.listdir(base):
                p = os.path.join(base, sub, name)
                if os.path.isfile(p):
                    add(p)
        except OSError:
            pass

    # ② 扫常见盘符下的 venv / 虚拟环境（含 opencv 的往往是这些）
    common_names = {"venv", "venv310", "venv311", "venv312", ".venv", "env", "py310", "py311", "py312"}
    for drive in ("E:\\", "D:\\", "F:\\", "C:\\"):
        if not os.path.isdir(drive):
            continue
        try:
            tops = os.listdir(drive)
        except OSError:
            continue
        for top in tops[:200]:
            if top.lower() in {"windows", "program files", "program files (x86)", "$recycle.bin"}:
                continue
            root_dir = os.path.join(drive, top)
            if not os.path.isdir(root_dir):
                continue
            try:
                subs = os.listdir(root_dir)
            except OSError:
                continue
            for sub in subs:
                if sub.lower() in common_names or "venv" in sub.lower():
                    p = os.path.join(root_dir, sub, "Scripts", "python.exe")
                    if os.path.isfile(p):
                        add(p)
    return out


def probe(exe: str) -> dict | None:
    try:
        r = subprocess.run([exe, "-c", PROBE], capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            return None
        import json as _json

        return _json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    print("=" * 70)
    print("Python 解释器探测")
    print("=" * 70)
    best: tuple[str, int] | None = None
    for exe in candidates():
        info = probe(exe)
        if info is None:
            print(f"  ✗ {exe}  （跑不起来）")
            continue
        flags = [k for k in ("cv2", "numpy", "yaml", "psutil", "mss", "dxcam", "vgamepad")
                 if info.get(k)]
        score = len(flags) + (10 if info.get("cv2") else 0)
        print(f"  {'✓' if info.get('cv2') else '·'} {exe}")
        print(f"      Python {info['ver']}   有: {', '.join(flags) or '（无）'}")
        if best is None or score > best[1]:
            best = (exe, score)

    if best is None:
        print("\n没找到可用的 Python。")
        return 1

    print(f"\n推荐解释器: {best[0]}")
    with open(CACHE, "w", encoding="utf-8") as f:
        f.write(best[0])
    print(f"已写入 {CACHE}（start.bat 会优先用它）")
    if not probe(best[0]).get("cv2"):
        print("\n推荐的这个也没装 opencv。跑：")
        print(f'  "{best[0]}" -m pip install -r "{os.path.join(ROOT, "requirements.txt")}"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
