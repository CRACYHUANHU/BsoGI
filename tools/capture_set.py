"""模板采集：交互式截图 + 批量裁剪 + 一键登记。

三种用法：

1. **交互式采集（推荐）**：把游戏切到目标界面，跑这个，
   它会抓一帧存下来，然后你在图上量框。

   ``python tools\\capture_set.py --set main_hud``

2. **从已有截图批量裁**：把框写进一个 yaml 清单，一次裁完

   ``python tools\\capture_set.py --batch crops.yaml``

3. **看图量坐标**：给底图画网格 + 鼠标坐标读数

   ``python tools\\capture_set.py --measure templates\\_raw\\main_hud_0.png``

裁剪清单格式（--batch 用）::

    source: templates/_raw/main_hud_0.png
    items:
      - name: hud_minimap
        box: [40, 40, 120, 120]
      - name: menu_btn_mail
        box: [1700, 300, 120, 48]
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml


def _anchors_path() -> str:
    return os.path.join(ROOT, "templates", "anchors.yaml")


def _register(name: str, have: bool = True) -> None:
    p = _anchors_path()
    with open(p, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if name not in data:
        data[name] = {"have": have, "desc": "（由 capture_set 新建）", "threshold": 0.85}
        print(f"  + anchors.yaml 新增 {name}")
    else:
        data[name]["have"] = have
    with open(p, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def cmd_grab(args) -> int:
    from bso_gi.capture import ScreenCapture
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    game = find_game_window(AZUR_PROMILIA)
    if game is None:
        print("找不到游戏窗口。先启动游戏，保持窗口化。")
        return 1
    out_dir = os.path.join(ROOT, "templates", "_raw")
    os.makedirs(out_dir, exist_ok=True)

    import cv2

    with ScreenCapture(game.hwnd) as cap:
        print(f"抓图后端: {cap.backend.name if cap.backend else '?'}")
        for i in range(args.count):
            f = cap.grab()
            path = os.path.join(out_dir, f"{args.set}_{i}.png")
            cv2.imwrite(path, f.image)
            print(f"  [{i}] {path}  ({f.width}x{f.height})")
            if i < args.count - 1:
                import time

                time.sleep(args.interval)
            else:
                print(f"\n下一步：\n  python tools/capture_set.py --measure {path}")
    return 0


def cmd_batch(args) -> int:
    import cv2

    with open(args.batch, encoding="utf-8") as f:
        spec = yaml.safe_load(f) or {}
    src = spec.get("source")
    if not src or not os.path.exists(src):
        print(f"底图不存在: {src}")
        return 1
    img = cv2.imread(src)
    if img is None:
        print(f"读不了图: {src}")
        return 1
    print(f"底图 {src}  {img.shape[1]}x{img.shape[0]}")
    n = 0
    for item in spec.get("items", []):
        name = item["name"]
        x, y, w, h = item["box"]
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > img.shape[1] or y + h > img.shape[0]:
            print(f"  ✗ {name}: 框越界 {item['box']}")
            continue
        out = os.path.join(ROOT, "templates", f"{name}.png")
        cv2.imwrite(out, img[y:y + h, x:x + w])
        _register(name, True)
        print(f"  ✓ {name}.png  ({w}x{h})")
        n += 1
    print(f"\n完成 {n}/{len(spec.get('items', []))}")
    return 0 if n else 1


def cmd_measure(args) -> int:
    """画网格 + 用鼠标读数取框。"""
    import cv2

    src = args.measure
    img = cv2.imread(src)
    if img is None:
        print(f"读不了图: {src}")
        return 1
    print(f"图 {src}  {img.shape[1]}x{img.shape[0]}")
    print("操作：按住左键拖一个框 → 松开后按 c 确认，r 重来，q 退出")
    print("      按 s 保存当前整图为带网格版本")

    win = "measure"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    state = {"p0": None, "p1": None, "drag": False}

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            state["p0"] = (x, y)
            state["p1"] = (x, y)
            state["drag"] = True
        elif event == cv2.EVENT_MOUSEMOVE and state["drag"]:
            state["p1"] = (x, y)
        elif event == cv2.EVENT_LBUTTONUP:
            state["drag"] = False
            state["p1"] = (x, y)
            p0, p1 = state["p0"], state["p1"]
            if p0 and p1:
                x0, y0 = min(p0[0], p1[0]), min(p0[1], p1[1])
                x1, y1 = max(p0[0], p1[0]), max(p0[1], p1[1])
                print(f"\n框: x={x0} y={y0} w={x1 - x0} h={y1 - y0}")
                print(f"  box: [{x0}, {y0}, {x1 - x0}, {y1 - y0}]")
                print("  要存成模板就：--batch 清单里写这个 box，或")
                print(f'  python tools/tpl.py crop --src "{src}" --box {x0},{y0},{x1 - x0},{y1 - y0} --name <名字>')

    cv2.setMouseCallback(win, on_mouse)

    base = img.copy()
    step = args.step
    for x in range(0, base.shape[1], step):
        cv2.line(base, (x, 0), (x, base.shape[0]), (0, 120, 0), 1)
    for y in range(0, base.shape[0], step):
        cv2.line(base, (0, y), (base.shape[1], y), (0, 120, 0), 1)

    while True:
        show = base.copy()
        if state["p0"] and state["p1"]:
            cv2.rectangle(show, state["p0"], state["p1"], (0, 255, 0), 2)
            x0, y0 = min(state["p0"][0], state["p1"][0]), min(state["p0"][1], state["p1"][1])
            x1, y1 = max(state["p0"][0], state["p1"][0]), max(state["p0"][1], state["p1"][1])
            cv2.putText(show, f"{x1 - x0}x{y1 - y0} @({x0},{y0})", (x0, max(14, y0 - 6)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
        # 缩小显示，方便一屏看全
        h, w = show.shape[:2]
        scale = min(1.0, 1500 / max(w, 1))
        if scale < 1.0:
            show = cv2.resize(show, (int(w * scale), int(h * scale)))
        cv2.imshow(win, show)
        k = cv2.waitKey(30) & 0xFF
        if k in (ord("q"), 27):
            break
        if k == ord("s"):
            out = os.path.join(ROOT, "templates", "_raw", "measure-saved.png")
            cv2.imwrite(out, show)
            print(f"已保存 {out}")
        if k == ord("r"):
            state["p0"] = state["p1"] = None
    cv2.destroyAllWindows()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("capture-set", description="模板采集")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--set", help="采集批次名（交互式抓图）")
    g.add_argument("--batch", help="批量裁剪清单 yaml")
    g.add_argument("--measure", help="打开图量坐标")
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--step", type=int, default=100, help="网格间距")
    args = ap.parse_args(argv)

    if args.set:
        return cmd_grab(args)
    if args.batch:
        return cmd_batch(args)
    return cmd_measure(args)


if __name__ == "__main__":
    sys.exit(main())
