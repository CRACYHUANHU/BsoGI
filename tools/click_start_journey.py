"""自动点「开始旅程」（游戏标题画面）。

标题画面居中偏下有个「开始旅程」按钮（1920x1080 时约 y=883，x 居中）。
用 OCR 找文字最稳（窗口大小变化也能定位），找不到就退回到经验坐标。

用法::

    python tools/click_start_journey.py [--dry-run]
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "click_start_journey_out.txt")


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


def main() -> int:
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        log("!! 没有游戏窗口")
        return 1

    from bso_gi.capture import ScreenCapture

    with ScreenCapture(w.hwnd) as cap:
        f = cap.grab()
        img = f.image
    H, W = img.shape[:2]

    # 先 OCR 找「开始旅程」
    cx = cy = None
    try:
        from bso_gi.capture.frame import Frame
        from bso_gi.vision.ocr import Ocr

        for r in Ocr().read(Frame(image=img)):
            text = getattr(r, "text", "")
            # OCR 可能把「开」认成「王」（字形相近），所以做模糊匹配
            if any(k in text for k in ("开始旅程", "始旅程", "開始旅程")):
                box = getattr(r, "box", None)
                if box:
                    x, y, bw, bh = box
                    cx, cy = x + bw // 2, y + bh // 2
                    log(f"OCR 找到「开始旅程」({cx},{cy}) 识别为 {text!r}")
                    break
    except Exception as e:  # noqa: BLE001
        log(f"OCR 失败（退到经验坐标）: {e}")

    if cx is None:
        # 经验坐标：1920x1080 时「开始旅程」在 (960, 883) 附近，按比例缩放
        cx, cy = int(W * 0.5), int(H * 0.817)
        log(f"用经验坐标 ({cx},{cy})")

    from bso_gi.input import InputController

    api.try_set_foreground(w.hwnd)
    time.sleep(0.5)
    with InputController(w.hwnd, backend="sendinput") as ctrl:
        ctrl.move_to(cx, cy)
        time.sleep(0.3)
        ctrl.click(cx, cy)
    log(f"已点击 ({cx},{cy})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
