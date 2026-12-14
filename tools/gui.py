"""GUI 的启动器：自动挑解释器、检查依赖、起窗口。

`tools/gui_tk.py` 只负责界面；这个文件负责"怎么起来"：
- 找到装了 cv2 的 Python（复用 `tools/find_python.py` 的逻辑）
- 依赖缺失时给出清单和装法
- 支持无控制台启动（解释器换成 pythonw）
- 崩溃时把 traceback 写进 logs/gui-crash.log

用法::

    python tools/gui.py          # 正常启动（带控制台，方便看日志）
    pythonw tools/gui.py         # 无控制台
"""
from __future__ import annotations

import os
import subprocess
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

CACHE = os.path.join(ROOT, "_python.txt")


def has_deps(exe: str) -> bool:
    try:
        r = subprocess.run([exe, "-c", "import cv2,numpy,yaml"],
                           capture_output=True, text=True, timeout=25)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def pick_python() -> str:
    env = os.environ.get("AP_LITE_PYTHON")
    if env and os.path.exists(env) and has_deps(env):
        return env
    if os.path.exists(CACHE):
        try:
            with open(CACHE, encoding="utf-8") as f:
                cached = f.read().strip()
            if cached and os.path.exists(cached) and has_deps(cached):
                return cached
        except OSError:
            pass
    if has_deps(sys.executable):
        return sys.executable
    return sys.executable


def check_deps() -> list[str]:
    missing = []
    for mod, pkg in (("cv2", "opencv-python-headless"), ("yaml", "pyyaml"),
                     ("numpy", "numpy")):
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    return missing


def main() -> int:
    os.chdir(ROOT)
    exe = pick_python()

    # 如果不是当前解释器，转交给它
    if os.path.abspath(exe).lower() != os.path.abspath(sys.executable).lower():
        print(f"切换到解释器: {exe}")
        return subprocess.call([exe, os.path.abspath(__file__), *sys.argv[1:]], cwd=ROOT)

    missing = check_deps()
    if missing:
        msg = "缺少依赖: " + ", ".join(missing)
        print(msg)
        print("装法（任选其一）:")
        print(f'  "{exe}" -m pip install -r "{os.path.join(ROOT, "requirements.txt")}"')
        print(f'  "{exe}" "{os.path.join(ROOT, "tools", "deps.py")}" --fetch')
        try:
            import tkinter as tk
            from tkinter import messagebox

            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("BsoGI 启动失败", msg + "\n\n装完后再启动。")
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 2

    try:
        import gui_tk

        return gui_tk.launch()
    except Exception:  # noqa: BLE001
        tb = traceback.format_exc()
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        path = os.path.join(ROOT, "logs", "gui-crash.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(tb)
        print(tb)
        print(f"\n崩溃日志已写入 {path}")
        try:
            import tkinter as tk
            from tkinter import messagebox

            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("BsoGI 崩溃", f"{tb[-800:]}\n\n详情: {path}")
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
