"""提权后执行的「启动游戏并自检」脚本。

用法（需要管理员权限）::

    Start-Process pythonw.exe -ArgumentList "tools\\admin_launch.py" -Verb RunAs

做的事：
1. 检查自己是不是管理员（不是就报错退出）
2. 启动官服 launcher（E:\AzurPromilia\1.0.2.2\launcher.exe）
3. 等窗口出现，OCR 找到「启动游戏」按钮，点它
4. 等游戏进程出现，等到游戏窗口就绪
5. 打印结果

为什么需要管理员：launcher.exe 的 manifest 是 highestAvailable，
在本机（管理员账户）会自动以管理员身份运行，而 Windows UIPI 会
**静默拦截**低权限进程发给高权限窗口的一切输入（SendInput/PostMessage
都返回 ACCESS_DENIED）。所以抓图能抓、点击不生效——必须提权。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LAUNCHER = r"E:\AzurPromilia\1.0.2.2\launcher.exe"
LAUNCH_DIR = r"E:\AzurPromilia\1.0.2.2"
GAME_EXE = r"E:\AzurPromilia\AzurPromilia_Game\AzurPromilia.exe"
LOG = os.path.join(ROOT, "logs", "admin_launch.log")


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    # 提权后那个 PowerShell 的 stdout 是 GBK 代码页，写 "✓" 会 UnicodeEncodeError。
    # 统一用 ASCII 安全写法：尝试打印，失败就 strip 非 ASCII。
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        try:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:  # noqa: BLE001
            pass
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def find_launcher_window(timeout: float = 60.0) -> int:
    from bso_gi.win32 import api

    api.set_process_dpi_aware()
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h in api.enum_windows(visible_only=True):
            try:
                title = api.get_window_text(h)
                cls = api.get_class_name(h)
                r = api.get_client_rect(h)
            except OSError:
                continue
            if ("星原" in title or "Promilia" in title) and r.width > 400 \
                    and "Chrome" in cls:
                return int(h)
        time.sleep(0.5)
    return 0


def ocr_find_launch_button(hwnd: int) -> tuple[int, int] | None:
    """OCR 找「启动游戏」，返回按钮中心客户区坐标。"""
    import cv2

    from bso_gi.capture import ScreenCapture
    from bso_gi.vision.ocr import Ocr

    with ScreenCapture(hwnd) as cap:
        f = cap.grab()
        img = f.image

    # 用 RGB 蓝色块更稳：按钮是亮蓝色
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (95, 120, 150), (115, 255, 255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    best_area = 0
    H, W = img.shape[:2]
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        area = w * h
        # 启动按钮：宽扁、在右下角、面积够大
        if w > W * 0.08 and w > h * 1.5 and y > H * 0.6 and area > best_area:
            best, best_area = (x, y, w, h), area
    if best:
        x, y, w, h = best
        cx, cy = x + w // 2, y + h // 2
        log(f"蓝色按钮: ({x},{y}) {w}x{h} → 中心 ({cx},{cy})")
        return cx, cy

    # 退路：OCR 直接读文字
    try:
        o = Ocr()
        res = o.read_text(img)
        for r in res:
            if "启动游戏" in getattr(r, "text", ""):
                box = getattr(r, "box", None)
                if box:
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    return int(sum(xs) / 4), int(sum(ys) / 4)
    except Exception as e:  # noqa: BLE001
        log(f"OCR 找按钮失败: {e}")

    # 经验坐标兜底
    log("没找到蓝色按钮，用经验坐标 (1285,864)")
    return 1285, 864


def main() -> int:
    log("=" * 50)
    log("admin_launch 启动")
    if not is_admin():
        log("!! 不是管理员权限，UIPI 会拦截对启动器/游戏的输入")
        return 2
    log("已是管理员 OK")

    from bso_gi.win32 import api

    api.set_process_dpi_aware()

    # 1) 启动器已在？没有就起
    import subprocess

    has = bool(find_launcher_window(timeout=1.0))
    if not has:
        log(f"启动启动器: {LAUNCHER}")
        subprocess.Popen([LAUNCHER], cwd=LAUNCH_DIR)
    else:
        log("启动器窗口已在")

    hwnd = find_launcher_window(timeout=90.0)
    if not hwnd:
        log("!! 等不到启动器窗口")
        return 1
    log(f"启动器窗口: 0x{hwnd:X}")
    time.sleep(4.0)  # 等界面渲染

    # 2) 找「启动游戏」并点
    pos = ocr_find_launch_button(hwnd)
    if pos is None:
        log("!! 没找到启动按钮")
        return 1
    cx, cy = pos

    from bso_gi.input import InputController

    api.try_set_foreground(hwnd)
    time.sleep(0.6)
    with InputController(hwnd, backend="sendinput") as ctrl:
        log(f"移动到 ({cx},{cy})")
        ctrl.move_to(cx, cy)
        time.sleep(0.4)
        log("点击")
        ctrl.click(cx, cy)

    # 3) 等游戏进程
    log("等游戏进程出现……")
    deadline = time.time() + 120
    game_pid = 0
    while time.time() < deadline:
        try:
            import psutil

            for p in psutil.process_iter(["name"]):
                n = (p.info.get("name") or "").lower()
                if n in ("azurpromilia.exe",):
                    game_pid = p.pid
                    break
        except Exception:  # noqa: BLE001
            pass
        if game_pid:
            break
        time.sleep(1.0)

    if game_pid:
        log(f"游戏进程出现: pid={game_pid}")
    else:
        log("!! 120 秒内没等到游戏进程")

    # 4) 等游戏窗口
    log("等游戏窗口……")
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    deadline = time.time() + 180
    win = None
    while time.time() < deadline:
        win = find_game_window(AZUR_PROMILIA)
        if win:
            break
        time.sleep(2.0)

    if win:
        log(f"游戏窗口就绪: {win.describe()}  客户区 {win.client_size}")
        log("== 成功 ==")
        return 0
    log("!! 180 秒内没等到游戏窗口（可能还在加载/登录）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
