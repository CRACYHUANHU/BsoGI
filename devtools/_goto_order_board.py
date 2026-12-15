"""一次性小脚本：确保游戏在「订单看板」页面（崩了就先拉起 + 进游戏）。

用法：python tools/_goto_order_board.py
"""
from __future__ import annotations

import json
import os
import sys
import time

ROOT = r"F:\GAMES\BsoGI"
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import _lead_ops as L  # noqa: E402
from bso_gi.capture import ScreenCapture  # noqa: E402
from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.vision.ocr import Ocr  # noqa: E402
from bso_gi.vision.screen_state import detect_state  # noqa: E402
from bso_gi.win32.window import AZUR_PROMILIA, find_game_window  # noqa: E402


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


OCR = Ocr()


def ocr_all(img):
    return OCR.read(Frame(image=img))


def grab():
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        return None, None
    with ScreenCapture(w.hwnd) as cap:
        f = cap.grab()
    return f.image, w


def wait_state(targets, timeout=90, poll=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        img, w = grab()
        if img is None:
            return "no_window"
        st, conf, ev = detect_state(Frame(image=img))
        if st in targets:
            return st
        time.sleep(poll)
    return "timeout"


def ensure_game():
    img, w = grab()
    if w is not None:
        return True
    log("游戏不在 → launch_game")
    L.cmd("launch_game", {}, timeout=200)
    for _ in range(30):
        time.sleep(3)
        img, w = grab()
        if w is not None:
            break
    if w is None:
        log("还是没拉到游戏窗口")
        return False
    # 等标题 → 点开始旅程
    for _ in range(40):
        img, w = grab()
        if img is None:
            time.sleep(2)
            continue
        got = [r for r in ocr_all(img) if "旅程" in getattr(r, "text", "")]
        if got:
            b = got[0].box
            L.click(b[0] + b[2] // 2, b[1] + b[3] // 2, settle=2.0)
            log("点了 开始旅程")
            break
        time.sleep(2)
    return True


def main() -> int:
    if not ensure_game():
        return 1
    st = wait_state({"main_hud", "menu", "home_inside", "home_hub"}, timeout=120)
    log(f"当前状态: {st}")
    for _ in range(5):
        if st == "main_hud":
            L.key(27, settle=2.0)
            st = wait_state({"menu", "main_hud"}, timeout=15)
            if st == "menu":
                L.click(750, 990, settle=2.5)
                img, w = grab()
                if img is not None and any("进入家园" in getattr(r, "text", "") for r in ocr_all(img)):
                    L.click(1267, 665, settle=3.0)
                    st = wait_state({"home_inside", "home_hub"}, timeout=90)
                    log(f"确认进入家园 → {st}")
                    if st in ("home_inside", "home_hub"):
                        break
        elif st == "home_inside":
            L.key(71, settle=2.5)   # G 家园中枢
            st = wait_state({"home_hub"}, timeout=15)
            log(f"按 G → {st}")
            if st == "home_hub":
                break
        elif st == "home_hub":
            break
        else:
            st = wait_state({"main_hud", "menu", "home_inside", "home_hub"}, timeout=30)
    if st != "home_hub":
        log(f"最终状态 {st}，没到家园中枢")
        return 1
    L.click(1538, 1004, settle=3.0)   # 订单看板
    img, w = grab()
    if img is not None and any("订单看板" in getattr(r, "text", "") for r in ocr_all(img)):
        log("已在 订单看板 页面")
        return 0
    log("点订单看板后没识别到标题")
    return 1


if __name__ == "__main__":
    sys.exit(main())
