"""Windows 快捷方式生成：桌面 / 开始菜单一键启动。

生成两个 .lnk：
- ``BsoGI 助手``        → 带控制台启动 GUI（能看日志）
- ``BsoGI 助手(静默)``  → pythonw 启动（无控制台）

用 PowerShell 的 WScript.Shell 来建，避免引第三方库。

用法::

    python tools/make_shortcut.py                # 建到桌面
    python tools/make_shortcut.py --menu         # 建到开始菜单
    python tools/make_shortcut.py --dir D:\\x    # 指定目录
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CACHE = os.path.join(ROOT, "_python.txt")


def _pick_python() -> str:
    if os.path.exists(CACHE):
        try:
            with open(CACHE, encoding="utf-8") as f:
                p = f.read().strip()
            if p and os.path.exists(p):
                return p
        except OSError:
            pass
    return sys.executable


def _make_link(path: str, target: str, args: str, workdir: str, desc: str,
               icon: str = "") -> bool:
    """用 PowerShell 的 WScript.Shell 建快捷方式。"""
    icon_part = f"$s.IconLocation = '{icon}';" if icon else ""
    ps = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}');"
        f"$s.TargetPath = '{target}';"
        f"$s.Arguments = '{args}';"
        f"$s.WorkingDirectory = '{workdir}';"
        f"$s.Description = '{desc}';"
        f"{icon_part}"
        f"$s.Save()"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("make-shortcut", description="生成启动快捷方式")
    ap.add_argument("--menu", action="store_true", help="建到开始菜单而不是桌面")
    ap.add_argument("--dir", help="指定输出目录")
    args = ap.parse_args(argv)

    bat = os.path.join(ROOT, "start.bat")
    icon = os.path.join(ROOT, "assets", "bso.ico")

    if args.dir:
        out_dir = args.dir
    elif args.menu:
        ad = os.environ.get("APPDATA", "")
        out_dir = os.path.join(ad, "Microsoft", "Windows", "Start Menu", "Programs")
    else:
        out_dir = os.path.join(os.path.expanduser("~"), "Desktop")
    os.makedirs(out_dir, exist_ok=True)

    # 只建一个快捷方式：指向 start.bat（它会自动提权，游戏是管理员权限）
    p = os.path.join(out_dir, "BsoGI.lnk")
    ok = _make_link(p, bat, "", ROOT, "蓝色星原 键鼠自动化助手", icon) \
        if os.path.exists(bat) else False
    if not ok:
        print("快捷方式创建失败。")
        return 1

    print(f"已创建：{p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
