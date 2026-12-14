"""模板候选生成：从一张截图上"猜"出哪些方块值得当模板。

思路：游戏 UI 的按钮/图标有三个特征
1. **边缘密**（有边框、有描边）
2. **局部对比高**（比周围亮或暗）
3. **形状规整**（宽高比在 0.4~2.5 之间，面积不太大也不太小）

把这三个条件过一遍，就能从一整屏里挑出几十个候选块，
再让用户从候选里指认"这个是邮件按钮、那个是签到按钮"，
比对着全图手工量坐标快得多。

用法::

    python tools/suggest.py --src templates/_raw/main_hud_0.png
    python tools/suggest.py --src xxx.png --max 40 --out crops.yaml

输出：
- 终端打印候选列表（编号、坐标、尺寸、边缘密度）
- 标注图 `out-suggested.png`（每个候选画框 + 编号）
- 可选 `crops.yaml`（批量裁剪清单骨架，直接丢给 capture_set.py --batch）
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def suggest(img, max_n: int = 60, min_area: int = 400, max_area_ratio: float = 0.12):
    """返回候选框列表 [(x, y, w, h, score)]。"""
    import cv2
    import numpy as np

    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 40, 120)

    # 游戏 UI 的按钮是"有边框的空心块"，Canny 出来只有描边，
    # 直接 findContours 会把整块背景当成一个外轮廓。
    # 所以先做闭运算把描边连成实心，再找轮廓，用轮廓的**内孔**定位按钮。
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
    closed = cv2.dilate(closed, np.ones((3, 3), np.uint8), iterations=1)

    max_area = int(h * w * max_area_ratio)
    boxes: list[tuple[int, int, int, int]] = []
    contours, hierarchy = cv2.findContours(closed, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    for i, c in enumerate(contours):
        x, y, bw, bh = cv2.boundingRect(c)
        area = bw * bh
        if area < min_area or area > max_area:
            continue
        ratio = bw / max(1, bh)
        if ratio < 0.35 or ratio > 2.8:
            continue
        if bw < 24 or bh < 16:
            continue
        # 只保留"内孔"轮廓（有父轮廓的），它们才是边框内部
        is_hole = hierarchy is not None and hierarchy[0][i][3] != -1
        patch_e = edges[y:y + bh, x:x + bw]
        density = float(np.count_nonzero(patch_e)) / max(1, patch_e.size)
        if density < 0.02:
            continue
        contrast = float(gray[y:y + bh, x:x + bw].std())
        if contrast < 12:
            continue
        score = density * 100 + contrast / 10 + (30 if is_hole else 0)
        boxes.append((x, y, bw, bh, round(score, 2)))

    # 合并重叠框（同一按钮被拆成多处的情况很常见）
    boxes.sort(key=lambda b: b[4], reverse=True)
    merged: list[tuple[int, int, int, int, float]] = []
    for b in boxes:
        x, y, bw, bh, s = b
        dup = False
        for m in merged:
            mx, my, mw, mh, _ = m
            ix = max(0, min(x + bw, mx + mw) - max(x, mx))
            iy = max(0, min(y + bh, my + mh) - max(y, my))
            inter = ix * iy
            if inter > 0.6 * min(bw * bh, mw * mh):
                dup = True
                break
        if not dup:
            merged.append(b)

    merged.sort(key=lambda b: b[4], reverse=True)
    return merged[:max_n]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("suggest-templates", description="从截图里猜模板候选")
    ap.add_argument("--src", required=True, help="底图路径")
    ap.add_argument("--max", type=int, default=40, help="最多给几个候选")
    ap.add_argument("--min-area", type=int, default=400, help="最小面积(px²)")
    ap.add_argument("--out", help="写出 crops.yaml 骨架（路径）")
    args = ap.parse_args(argv)

    import cv2

    img = cv2.imread(args.src)
    if img is None:
        print(f"读不了 {args.src}")
        return 1
    print(f"底图 {args.src}  {img.shape[1]}x{img.shape[0]}")

    cands = suggest(img, max_n=args.max, min_area=args.min_area)
    if not cands:
        print("没找到候选。可能图太素，或 min-area 太大。")
        return 1

    print(f"\n{len(cands)} 个候选（按可信度排序）：")
    print(f"  {'编号':<4} {'位置':<16} {'尺寸':<12} 得分")
    for i, (x, y, w, h, s) in enumerate(cands, 1):
        print(f"  {i:<4} ({x:4d},{y:4d})      {w:3d}x{h:<3d}     {s:.1f}")

    marked = img.copy()
    for i, (x, y, w, h, s) in enumerate(cands, 1):
        color = (0, 255, 0) if i <= 10 else (0, 180, 255) if i <= 25 else (180, 180, 180)
        cv2.rectangle(marked, (x, y), (x + w, y + h), color, 2)
        cv2.putText(marked, str(i), (x + 2, max(12, y - 3)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    out_img = os.path.splitext(args.src)[0] + "-suggested.png"
    cv2.imwrite(out_img, marked)
    print(f"\n标注图: {out_img}")

    if args.out:
        import yaml

        items = []
        for i, (x, y, w, h, s) in enumerate(cands, 1):
            items.append({"name": f"TODO_{i}", "box": [int(x), int(y), int(w), int(h)]})
        spec = {"source": args.src.replace("\\", "/"), "items": items}
        with open(args.out, "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f, allow_unicode=True, sort_keys=False)
        print(f"清单骨架: {args.out}")
        print("把 TODO_1 / TODO_2 … 改成 anchors.yaml 里的名字，再跑：")
        print(f"  python tools/capture_set.py --batch {args.out}")

    print("\n下一步：打开标注图，对着编号找你要的按钮，")
    print("然后 python tools/tpl.py crop --src <底图> --box x,y,w,h --name <名字>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
