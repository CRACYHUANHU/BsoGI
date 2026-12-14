"""编码搜索：在截图里找"可能是游戏内码"的文字并裁剪出来。

背景：多数国产手游的 PC 端，昵称旁边/设置里会显示一串 UID。
真机调试时把游戏内码带上，能对上"这台机器跑的是哪个号"，
出问题时也方便你定位。

做法：用 OCR 把整屏文字读出来，按"纯数字或数字+少量字母、长度 6~12"筛，
把命中的区域裁出来存到 `logs/uid/`，再打印位置。

用法::

    python tools/find_uid.py                     # 抓游戏窗口
    python tools/find_uid.py --src shot.png      # 用已有截图
    python tools/find_uid.py --min-len 8 --keep  # 只留长数字
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CAND = re.compile(r"^[A-Za-z0-9_\-]{6,16}$")
DIGITS = re.compile(r"\d{6,}")


def normalize(text: str) -> str:
    """去掉分隔符和常见噪声字符。

    OCR 经常把 `193******53` 读成 `193******53`（星号）或带全角符号，
    也可能把 `：UID 123456` 读成 `: UID 123456`。这里统一处理。
    """
    t = re.sub(r"[\s:：·.\-_/\\|]", "", text)
    t = t.replace("*", "").replace("＊", "")
    t = re.sub(r"[（）()\[\]【】]", "", t)
    return t


def is_candidate(text: str, min_len: int, max_len: int) -> tuple[bool, str]:
    compact = normalize(text)
    # 去掉常见前缀
    for prefix in ("UID", "uid", "Uid", "ID", "id", "内码"):
        if compact.startswith(prefix):
            compact = compact[len(prefix):]
            break
    if not (min_len <= len(compact) <= max_len):
        return False, compact
    nd = sum(c.isdigit() for c in compact)
    # 数字要占多数，且总数字不少于 4 个
    if nd >= 4 and nd >= max(4, len(compact) * 0.5):
        return True, compact
    return False, compact


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("find-uid", description="在截图里找可能的游戏内码")
    ap.add_argument("--src", help="已有截图；不给就抓游戏窗口")
    ap.add_argument("--min-len", type=int, default=6)
    ap.add_argument("--max-len", type=int, default=16)
    ap.add_argument("--min-conf", type=float, default=0.5)
    ap.add_argument("--keep", action="store_true", help="把所有候选图存到 logs/uid/")
    args = ap.parse_args(argv)

    import cv2

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.ocr import Ocr

    if args.src:
        img = cv2.imread(args.src)
        if img is None:
            print(f"读不了 {args.src}")
            return 1
        frame = Frame(image=img)
        source = args.src
    else:
        from bso_gi.capture import ScreenCapture
        from bso_gi.win32 import api
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

        api.set_process_dpi_aware()
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("找不到游戏窗口。可以先用 --src 指定一张截图。")
            return 1
        with ScreenCapture(game.hwnd) as cap:
            frame = cap.grab()
            print(f"抓图后端: {cap.backend.name if cap.backend else '?'}")
        source = "(游戏窗口)"

    o = Ocr()
    print(f"OCR 引擎: {o.name}（真实 OCR = {o.is_real}）  图: {source}  {frame.width}x{frame.height}")
    if not o.is_real:
        print("没有真实 OCR 引擎（只有数字兜底），识别不了带字母的码。")
        return 1

    results = o.read(frame, min_conf=args.min_conf)
    print(f"共识别 {len(results)} 块文本\n")

    hits = []
    for r in results:
        ok, compact = is_candidate(r.text, args.min_len, args.max_len)
        if ok:
            hits.append((r, compact))

    if not hits:
        print("没找到像内码的东西。可能内码没显示在画面上，换到设置/个人信息页再试。")
        return 1

    out_dir = os.path.join(ROOT, "logs", "uid")
    if args.keep:
        os.makedirs(out_dir, exist_ok=True)

    print("候选内码：")
    for i, (r, compact) in enumerate(hits, 1):
        print(f"  [{i}] {r.text!r}  ->  {compact}   conf={r.confidence:.2f}  "
              f"box=({r.x},{r.y},{r.w},{r.h})")
        if args.keep:
            crop = frame.image[r.y - frame.offset[1]:r.y - frame.offset[1] + r.h,
                               r.x - frame.offset[0]:r.x - frame.offset[0] + r.w]
            p = os.path.join(out_dir, f"cand_{i}_{compact}.png")
            cv2.imwrite(p, crop)
            print(f"       -> {p}")

    print("\n提示：拿不准哪个是内码的话，把 candidates 图发出来对照游戏界面即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
