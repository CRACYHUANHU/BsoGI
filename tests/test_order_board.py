"""订单看板任务的小工具测试（纯函数，不依赖游戏/OCR/网络）。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.tasks.builtin.order_board import (  # noqa: E402
    BTN_START, QTY_FIELD, OrderBoardTask,
)

OK = 0
FAIL = 0


def check(name: str, cond: bool) -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}")


def main() -> int:
    boxes = [
        (763, 486, 57, 27, 0, 38),
        (1063, 486, 57, 27, 1, 48),
        (1363, 485, 69, 29, 0, 500),
    ]
    f = OrderBoardTask._need_for
    check("第一张订单 0/38 → 还差 38", f("", boxes, 797) == 38)
    check("第二张订单 1/48 → 还差 47", f("", boxes, 1097) == 47)
    check("第三张订单 0/500 → 还差 500", f("", boxes, 1400) == 500)
    check("离得远的 x → None", f("", boxes, 10000) is None)
    check("已有超过需要 → 0", f("", [(0, 0, 10, 10, 9, 5)], 2) == 0)
    check("空列表 → None", f("", [], 100) is None)

    # 坐标常量合理（1920x1080 内）
    check("QTY_FIELD 在屏幕内", 0 < QTY_FIELD[0] < 1920 and 0 < QTY_FIELD[1] < 1080)
    check("BTN_START 在屏幕内", 0 < BTN_START[0] < 1920 and 0 < BTN_START[1] < 1080)

    t = OrderBoardTask({"max_orders": 2, "produce": False, "refresh_enabled": False})
    check("配置 max_orders 生效", t.max_orders == 2)
    check("配置 produce 生效", t.do_produce is False)
    check("配置 refresh_enabled 生效", t.refresh_enabled is False)
    check("默认 produce=True", OrderBoardTask({}).do_produce is True)
    check("默认 refresh_enabled=True", OrderBoardTask({}).refresh_enabled is True)

    print("--------------------------------------------------------------")
    print(f"{OK} ok / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
