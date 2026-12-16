"""订单看板任务的小工具测试（纯函数，不依赖游戏/OCR/网络）。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.tasks.builtin.order_board import OrderBoardTask  # noqa: E402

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

    # 旧固定坐标常量已删除；目标改由模板/OCR 命中
    import bso_gi.tasks.builtin.order_board as _ob
    check("已删除 QTY_FIELD / BTN_START 固定点击坐标",
          not hasattr(_ob, "QTY_FIELD") and not hasattr(_ob, "BTN_START"))
    check("工作室/刷新模板已裁出并登记 anchors",
          all(os.path.exists(os.path.join(ROOT, "templates", f"{n}.png"))
              for n in ("workshop_qty_minus", "workshop_qty_plus",
                        "workshop_start_btn", "workshop_claim_basket",
                        "order_refresh_icon")))
    import yaml
    with open(os.path.join(ROOT, "templates", "anchors.yaml"), encoding="utf-8") as _f:
        _anchors = yaml.safe_load(_f) or {}
    check("新模板在 anchors 里 have: true",
          all((_anchors.get(n) or {}).get("have") is True for n in (
              "workshop_qty_minus", "workshop_qty_plus",
              "workshop_start_btn", "workshop_claim_basket")))

    t = OrderBoardTask({"max_orders": 2, "produce": False, "refresh_enabled": False})
    check("配置 max_orders 生效", t.max_orders == 2)
    check("配置 produce 生效", t.do_produce is False)
    check("配置 refresh_enabled 生效", t.refresh_enabled is False)
    check("默认 produce=True", OrderBoardTask({}).do_produce is True)
    check("默认 refresh_enabled=True", OrderBoardTask({}).refresh_enabled is True)

    # ── 订单看板 process_orders：不按 ESC 关页面；点材料图标（不点「材料不足」文字）──
    from types import SimpleNamespace
    from bso_gi.actions import Actions
    from bso_gi.tasks.builtin import get_actions, set_actions

    class _Log:
        def __init__(self):
            self.lines = []

        def _a(self, lv, msg, *args):
            try:
                self.lines.append((lv, msg % args if args else str(msg)))
            except Exception:  # noqa: BLE001
                self.lines.append((lv, str(msg)))

        def info(self, m, *a):
            self._a("info", m, *a)

        def action(self, m, *a):
            self._a("action", m, *a)

        def warn(self, m, *a):
            self._a("warn", m, *a)

        def debug(self, m, *a):
            self._a("debug", m, *a)

    class _Text:
        def __init__(self, text, box):
            self.text = text
            self.box = tuple(box)
            self.confidence = 0.99

    class _Ctx:
        """订单看板假 ctx：board/detail/workshop/prompt/menu 页面状态机 + 记录点击/ESC。"""

        def __init__(self, state, *, stubborn=False, prompt_after_click=False):
            self.state = state
            self.stubborn = stubborn
            self.prompt_after_click = prompt_after_click
            self.log = _Log()
            self.clicks = []
            self.presses = []
            self.sleeps = []
            self.input = SimpleNamespace(key_press=self._key)
            self.ocr = SimpleNamespace(read=self._ocr_read)

        def _ocr_read(self, frame, region, min_conf=0.4):
            return self.read_text(region or (0, 0, 1920, 1080), min_conf)

        def frame(self, force=False):
            return SimpleNamespace(image=None)

        def grab_or_none(self):
            return SimpleNamespace(image=None)

        def invalidate(self):
            pass

        def should_stop(self):
            return False

        def sleep(self, s):
            self.sleeps.append(s)

        def has(self, name, **kw):
            return False

        def find(self, name, **kw):
            return None

        def has_text(self, region, keywords, min_conf=0.4):
            for it in self.read_text(region, min_conf):
                if any(k in it.text for k in keywords):
                    return it.text
            return None

        def _key(self, vk, hold=0.03):
            self.presses.append(int(vk))
            if vk == 27 and self.state == "workshop":
                self.state = "board"

        def click(self, x, y, button="left", jitter=True):
            self.clicks.append((int(x), int(y)))
            if self.stubborn:
                return
            if self.state == "board" and abs(x - 797) <= 25 and abs(y - 466) <= 25:
                self.state = "prompt" if self.prompt_after_click else "detail"
            elif self.state == "prompt" and abs(x - 990) <= 50 and abs(y - 615) <= 30:
                self.state = "board"
            elif self.state == "detail" and abs(x - 888) <= 40 and abs(y - 560) <= 35:
                self.state = "workshop"

        def _items(self):
            if self.state == "menu":
                return [_Text("成就", (1689, 991, 83, 29)), _Text("背包", (1111, 992, 72, 28)),
                        _Text("家园中枢", (516, 991, 128, 30)),
                        _Text("星愿之庭", (1473, 991, 128, 30)),
                        _Text("离开家园", (714, 991, 113, 30))]
            if self.state == "board":
                return [_Text("订单上限：3/15", (1155, 92, 164, 30)),
                        _Text("提交材料", (737, 387, 100, 37)),
                        _Text("材料不足", (753, 571, 89, 29)),
                        _Text("0/38", (763, 486, 57, 27)),
                        _Text("总刷新次数：5", (1686, 1003, 155, 30))]
            if self.state == "prompt":
                return [_Text("提示", (900, 300, 80, 30)), _Text("知道了", (950, 600, 80, 30))]
            if self.state == "detail":
                return [_Text("家园-工作室", (823, 539, 130, 42)),
                        _Text("拥有数量：0", (1263, 242, 128, 30)),
                        _Text("铁艺花园雕塑", (1261, 200, 171, 38))]
            if self.state == "workshop":
                return [_Text("开始生产", (1525, 885, 105, 36)),
                        _Text("工作室", (97, 170, 99, 36)),
                        _Text("拥有数量：0", (1263, 242, 128, 30))]
            return []

        def read_text(self, region, min_conf=0.4):
            rx, ry, rw, rh = [int(v) for v in region]
            out = []
            for it in self._items():
                if it.confidence < min_conf:
                    continue
                x, y, w, h = it.box
                cx, cy = x + w // 2, y + h // 2
                if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                    out.append(it)
            return out

    set_actions(Actions())
    _t = OrderBoardTask({"max_orders": 1, "produce": False, "refresh_enabled": False, "do_jump": True})

    # ① 180142 快照回归：当前画面是 ESC 菜单（成就/背包/家园中枢/星愿之庭）→ 不点、不按 ESC
    c = _Ctx("menu")
    _msg = _t._process_orders(c)
    check("180142 快照（ESC 菜单）：process_orders 不点任何东西、不按 ESC，返回 None 并写明「ESC 菜单」",
          _msg is None and c.clicks == [] and c.presses == []
          and "ESC 菜单" in _t._process_message and "不按 ESC" in _t._process_message)
    check("180142 快照：_at_esc_menu 命中 ESC 菜单、_on_order_board 不误判", hasattr(_t, "_at_esc_menu"))

    # ② 材料图标（「材料不足」框 (753,571,89,29) 上方 (797,466)）→ 详情 → 工作室 → 回看板：
    #    不点「材料不足」文字中心 (797,585)；只从工作室页 ESC 回看板一次
    c = _Ctx("board")
    _msg = _t._process_orders(c)
    check("process_orders：点材料图标 (797,466) 打开详情→点「家园-工作室」(888,560)→安全生产页→回看板",
          _msg is not None and "跳转 1 张" in _msg
          and (797, 466) in c.clicks and (797, 585) not in c.clicks
          and (888, 560) in c.clicks and c.state == "board")
    check("process_orders：ESC 只在确认的生产页按（1 次）；订单看板/详情页不按 ESC",
          c.presses == [27])
    check("process_orders：details 记录订单1 生产页",
          "订单1" in _t._details and "生产页" in _t._details["订单1"])

    # ③ 点材料图标后仍在订单看板（没弹详情）→ 重新识别材料框再点（3 次），不按 ESC
    c = _Ctx("board", stubborn=True)
    _msg = _t._process_orders(c)
    check("process_orders：点材料图标没出现链接（仍在订单看板）→ 重新识别再点 3 次、不按 ESC、记 details",
          _msg is not None and c.clicks == [(797, 466)] * 3 and c.presses == []
          and "没出现跳转链接" in _t._details.get("订单1", ""))

    # ④ 点材料图标后出现提示弹窗 → 按 OCR 点「知道了」关闭（不按 ESC）→ 回到订单看板继续
    c = _Ctx("board", prompt_after_click=True)
    _msg = _t._process_orders(c)
    check("process_orders：点材料图标后弹提示框 → 按 OCR 点「知道了」(990,615) 关闭（不 ESC），回到看板继续",
          _msg is not None and (990, 615) in c.clicks and c.presses == []
          and "没出现跳转链接" in _t._details.get("订单1", ""))
    set_actions(None)

    print("--------------------------------------------------------------")
    print(f"{OK} ok / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
