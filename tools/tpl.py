"""模板管理：查看清单状态、一键裁剪、批量校验。

这是"你回来后要干的活"的自动化：给一张底图，按框裁出模板并自动登记。
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TPL = os.path.join(ROOT, "templates")

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _load_anchors():
    path = os.path.join(TPL, "anchors.yaml")
    with open(path, encoding="utf-8") as f:
        return path, yaml.safe_load(f) or {}


def _save_anchors(path, data):
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def cmd_list(args) -> int:
    _, data = _load_anchors()
    done = [k for k, v in data.items() if v.get("have")]
    todo = [k for k, v in data.items() if not v.get("have")]
    print(f"已采集 {len(done)} / 共 {len(data)}\n")
    if done:
        print("✅ 已采集:")
        for k in done:
            png = os.path.join(TPL, f"{k}.png")
            ok = "OK" if os.path.exists(png) else "!! 缺 png"
            print(f"   {k:24s} {ok}  {data[k].get('desc', '')}")
    if todo and not args.done_only:
        print("\n⬜ 待采集:")
        for k in todo:
            print(f"   {k:24s} {data[k].get('desc', '')}")
    return 0


def cmd_crop(args) -> int:
    """从底图裁一块存成模板，并自动把 anchors.yaml 里对应项置为 have: true。"""
    import cv2

    if not os.path.exists(args.src):
        print(f"底图不存在: {args.src}")
        return 1
    img = cv2.imread(args.src)
    if img is None:
        print(f"读不了图: {args.src}")
        return 1
    x, y, w, h = (int(v) for v in args.box.split(","))
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > img.shape[1] or y + h > img.shape[0]:
        print(f"框超出图像范围（图 {img.shape[1]}x{img.shape[0]}，请求 {args.box}）")
        return 1
    crop = img[y:y + h, x:x + w]
    out = args.to or os.path.join(TPL, f"{args.name}.png")
    if not out.endswith(".png"):
        out += ".png"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    cv2.imwrite(out, crop)
    print(f"已保存 {out}  ({w}x{h})")

    if args.name:
        path, data = _load_anchors()
        if args.name in data:
            data[args.name]["have"] = True
            _save_anchors(path, data)
            print(f"anchors.yaml: {args.name} -> have: true")
        else:
            print(f"提醒：anchors.yaml 里没有 {args.name} 这一项，需要手工加一条")
    return 0


def cmd_new(args) -> int:
    """登记一个新的模板项（还没图时用）。"""
    path, data = _load_anchors()
    if args.name in data:
        print(f"{args.name} 已存在")
        return 0
    data[args.name] = {"have": False, "desc": args.desc or "", "threshold": 0.85}
    _save_anchors(path, data)
    print(f"已登记 {args.name}")
    return 0


def cmd_grid(args) -> int:
    """在底图上画网格，方便你读坐标。"""
    import cv2

    img = cv2.imread(args.src)
    if img is None:
        print(f"读不了图: {args.src}")
        return 1
    step = args.step
    color = (0, 255, 0)
    for x in range(0, img.shape[1], step):
        cv2.line(img, (x, 0), (x, img.shape[0]), color, 1)
        cv2.putText(img, str(x), (x + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1)
    for y in range(0, img.shape[0], step):
        cv2.line(img, (0, y), (img.shape[1], y), color, 1)
        cv2.putText(img, str(y), (2, y + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1)
    out = args.out or os.path.join(TPL, "_raw", "grid.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cv2.imwrite(out, img)
    print(f"网格图已保存: {out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("BsoGI-tpl", description="模板管理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="列出模板采集状态")
    p.add_argument("--done-only", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("crop", help="从底图裁一个模板")
    p.add_argument("--src", required=True, help="底图路径")
    p.add_argument("--box", required=True, help="x,y,w,h")
    p.add_argument("--name", help="登记到 anchors.yaml 的名字")
    p.add_argument("--to", help="输出路径（默认 templates/<name>.png）")
    p.set_defaults(func=cmd_crop)

    p = sub.add_parser("new", help="登记一个新模板项")
    p.add_argument("--name", required=True)
    p.add_argument("--desc", default="")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("grid", help="给底图画坐标网格")
    p.add_argument("--src", required=True)
    p.add_argument("--step", type=int, default=50)
    p.add_argument("--out")
    p.set_defaults(func=cmd_grid)

    args = ap.parse_args(argv)
    if yaml is None:
        print("需要 pyyaml")
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
