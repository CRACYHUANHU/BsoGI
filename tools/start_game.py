"""由管理员 GUI 通过命令通道调用：启动游戏（启动器 → 点「启动游戏」→ 等窗口）。

为什么单独写一个：GUI 进程里跑的是旧代码（没有 _cmd_launch_game），
但它的 `run_tool` 动作能用 —— 它用 subprocess 调 tools/xxx.py，
子进程**继承 GUI 的管理员权限**。

所以流程是：
    普通权限的我 写 logs/gui_cmd.json {"action":"run_tool","args":{"script":"start_game.py"}}
    → 管理员 GUI 跑 subprocess([python, tools/start_game.py])
    → 这个脚本（管理员权限）启动启动器并点击「启动游戏」
    → 游戏起来 → 写 logs/start_game_out.txt
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "start_game_out.txt")


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        pass


def _launcher_path() -> str:
    try:
        import yaml

        p = os.path.join(ROOT, "configs", "tasks", "open_game.yaml")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                c = yaml.safe_load(f) or {}
            lp = c.get("launcher")
            if lp and os.path.exists(lp):
                return lp
    except Exception:  # noqa: BLE001
        pass
    return r"E:\AzurPromilia\1.0.2.2\launcher.exe"


def main() -> int:
    import ctypes

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    log(f"start_game.py 开始  管理员={admin}")

    w = find_game_window(AZUR_PROMILIA)
    if w:
        log(f"游戏窗口已存在: {w.describe()}")
        return 0

    lp = _launcher_path()
    log(f"启动器: {lp}")
    if not os.path.exists(lp):
        log("!! 启动器不存在")
        return 1

    subprocess.Popen([lp], cwd=os.path.dirname(lp))
    log("已拉起启动器，等窗口……")

    hwnd = 0
    for _ in range(30):
        for h in api.enum_windows(visible_only=False):
            t = api.get_window_text(h)
            if "蓝色星原" not in t:
                continue
            try:
                pid = api.get_window_process_id(h)
                import psutil
                name = (psutil.Process(pid).name() or "").lower()
            except Exception:
                continue
            if name != "launcher.exe":
                continue
            r = api.get_client_rect(h)
            if r.width > 500:
                hwnd = int(h)
                break
        if hwnd:
            break
        time.sleep(1.0)
    if hwnd and not api.user32.IsWindowVisible(hwnd):
        # 启动器窗口可能是隐藏的（Electron 在后台）—— 显示出来
        api.user32.ShowWindow(hwnd, 5)   # SW_SHOW
        time.sleep(1.0)
        log(f"启动器窗口是隐藏的，已 ShowWindow(5)")
    if not hwnd:
        log("!! 等不到启动器窗口")
        return 1
    log(f"启动器窗口 0x{hwnd:X}")
    time.sleep(4)

    # 找「启动游戏」蓝色按钮
    import cv2

    from bso_gi.capture import ScreenCapture

    with ScreenCapture(hwnd) as cap:
        f = cap.grab()
        img = f.image
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (95, 120, 150), (115, 255, 255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    H, W = img.shape[:2]
    best, best_area = None, 0
    for c in contours:
        x, y, w_, h_ = cv2.boundingRect(c)
        if w_ > W * 0.08 and w_ > h_ * 1.5 and y > H * 0.6 and w_ * h_ > best_area:
            best, best_area = (x, y, w_, h_), w_ * h_
    if best:
        x, y, w_, h_ = best
        cx, cy = x + w_ // 2, y + h_ // 2
        log(f"按钮: ({cx},{cy})")
    else:
        cx, cy = 1285, 864
        log("按钮用经验坐标 (1285,864)")

    from bso_gi.input import InputController

    api.try_set_foreground(hwnd)
    time.sleep(0.5)
    with InputController(hwnd, backend="sendinput") as ctrl:
        ctrl.move_to(cx, cy)
        time.sleep(0.3)
        ctrl.click(cx, cy)
    log(f"已点击 ({cx},{cy})")

    # 等游戏窗口
    for i in range(90):
        time.sleep(2.0)
        w = find_game_window(AZUR_PROMILIA)
        if w:
            log(f"游戏窗口就绪: {w.describe()}")
            return 0
    log("!! 等不到游戏窗口")
    return 1


if __name__ == "__main__":
    sys.exit(main())
