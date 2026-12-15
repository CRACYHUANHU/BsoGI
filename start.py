#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""启动器：双击即可用。

它做的事：
1. 切到项目目录
2. **挑一个真正装了 opencv 的 Python**（本机有多个解释器，直接调
   `python` 可能挑到没装 cv2 的那个）
3. 检查核心依赖，缺就给出装法
4. 打开 GUI

挑选顺序：
  ① 环境变量 ``AP_LITE_PYTHON``
  ② 项目根目录的 ``_python.txt``（由 ``tools/find_python.py`` 生成）
  ③ 当前解释器（装了 cv2 就用）
  ④ ``tools/find_python.py`` 自动扫一遍

命令行用法（不开窗口）::

    start.bat doctor
    start.bat run --once
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
CACHE = os.path.join(ROOT, "_python.txt")


def _has_deps(exe: str) -> bool:
    code = "import cv2,numpy,yaml;print('ok')"
    try:
        r = subprocess.run([exe, "-c", code], capture_output=True, text=True, timeout=25)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _pick_python() -> str:
    env = os.environ.get("AP_LITE_PYTHON")
    if env and os.path.exists(env) and _has_deps(env):
        return env
    if os.path.exists(CACHE):
        try:
            with open(CACHE, encoding="utf-8") as f:
                cached = f.read().strip()
            if cached and os.path.exists(cached) and _has_deps(cached):
                return cached
        except OSError:
            pass
    if _has_deps(sys.executable):
        return sys.executable
    # 让 find_python 重新扫一遍
    try:
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "find_python.py")],
                       capture_output=True, timeout=180)
        if os.path.exists(CACHE):
            with open(CACHE, encoding="utf-8") as f:
                cached = f.read().strip()
            if cached and os.path.exists(cached) and _has_deps(cached):
                return cached
    except Exception:  # noqa: BLE001
        pass
    return sys.executable


def _banner():
    print("=" * 60)
    print("  BsoGI · 蓝色星原：旅谣 键鼠自动化助手")
    print("=" * 60)


def main() -> int:
    os.chdir(ROOT)
    _banner()
    args = sys.argv[1:]

    exe = _pick_python()

    # 无参数时先给"现在能跑到哪一步"的结论，再开界面——
    # 新用户最需要的是一眼看懂下一步该干什么
    if not args:
        print(f"解释器: {exe}")
        try:
            subprocess.call([exe, os.path.join(ROOT, "tools", "onboarding.py")])
        except Exception:  # noqa: BLE001
            pass
        print("\n接下来打开图形界面（也可以在上面的提示里直接照做）……\n")
        args = ["gui"]
    else:
        print(f"解释器: {exe}")

    if not _has_deps(exe):
        print("\n缺少核心依赖（opencv / numpy / pyyaml）。装法（任选其一）：")
        print(f'  "{exe}" -m pip install -r "{os.path.join(ROOT, "requirements.txt")}"')
        print(f'  "{exe}" "{os.path.join(ROOT, "tools", "deps.py")}" --fetch')
        print(f'  "{exe}" "{os.path.join(ROOT, "tools", "deps.py")}" --install')
        input("\n按回车退出……")
        return 2

    cmd = [exe, "-m", "bso_gi"] + args
    print("运行:", " ".join(cmd))
    return subprocess.call(cmd, cwd=ROOT)


def _frozen_main() -> int:
    """PyInstaller 冻结入口（BsoGI.exe）：默认直接开 GUI；带子命令时走 CLI。

    - 窗口版（--windowed）下 sys.stdout/stderr 可能是 None：先兜底到 devnull；
    - 先 ensure_user_data：把 _MEIPASS 的 configs/templates/assets 只补缺失复制到 exe 同级；
    - 日志写到 exe 同级 logs/（可写数据）；
    - 默认 GUI；`BsoGI.exe doctor` 等 CLI 子命令仍可用（不依赖外部 Python）。
    """
    import io

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    from bso_gi.paths import BUNDLE_DIR, LOG_DIR, ensure_user_data
    from bso_gi.config import ensure_dirs

    try:
        ensure_user_data()
    except Exception:  # noqa: BLE001
        pass
    ensure_dirs()
    try:
        from bso_gi.win32 import api

        api.set_process_dpi_aware()
    except Exception:  # noqa: BLE001
        pass
    try:
        from bso_gi.logger import setup_logging

        setup_logging(level="INFO", log_dir=LOG_DIR, to_console=False, prefix="BsoGI")
    except Exception:  # noqa: BLE001
        pass

    args = [a for a in sys.argv[1:] if a not in ("--windowed", "--noconsole")]
    if not args or args[0] in ("gui", "--gui"):
        tools_dir = os.path.join(BUNDLE_DIR, "tools")
        if os.path.isdir(tools_dir) and tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from gui_tk import launch  # type: ignore[no-redef]

        return launch()
    from bso_gi.cli import main as _cli_main

    return _cli_main(args)


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        sys.exit(_frozen_main())
    sys.exit(main())
