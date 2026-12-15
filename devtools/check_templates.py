"""《模板体检》：templates/*.png 在每个真实帧上的最佳匹配分 vs anchors 阈值。

用法:
    python tools/check_templates.py            # 全量收集（最多 60 帧）
    python tools/check_templates.py --quick    # 快速（少量帧，all_checks 用）
    python tools/check_templates.py --json report.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from devtools.frame_scan import (TEMPLATES_DIR, collect_frames, load_anchors,  # noqa: E402
                               match_template)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("check-templates")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--json", default="")
    ap.add_argument("--strict", action="store_true", help="有低分模板时返回非 0")
    args = ap.parse_args(argv)
    anchors = load_anchors()
    frames = collect_frames(quick=args.quick, max_frames=args.max_frames)
    names = sorted(f[:-4] for f in os.listdir(TEMPLATES_DIR) if f.endswith(".png"))
    print(f"模板体检：{len(names)} 个模板 × {len(frames)} 帧（阈值取 anchors.yaml）")
    rows, low = [], []
    for name in names:
        a = anchors.get(name) or {}
        threshold = float(a.get("threshold", 0.82))
        best, best_frame, best_pos = -1.0, "", None
        for fp in frames:
            score, pos = match_template(name, fp, threshold=threshold)
            if score is not None and score > best:
                best, best_frame, best_pos = score, fp, pos
        row = {
            "name": name, "threshold": threshold, "best": round(best, 3),
            "frame": os.path.relpath(best_frame, ROOT) if best_frame else "",
            "pos": best_pos, "low": best < threshold, "have": bool(a.get("have")),
        }
        rows.append(row)
        if best < threshold:
            if best >= 0.72:
                sug = f"可降阈值到 {max(0.70, round(best - 0.06, 2)):.2f}"
            else:
                sug = "建议重裁模板 / 文字按钮改用 OCR"
            low.append(row)
            print(f"  [LOW] {name:<28s} best={best:.3f} < {threshold:.2f} "
                  f"@ {row['frame']} {best_pos}  → {sug}")
    rows.sort(key=lambda r: r["best"] - r["threshold"])
    print("-" * 78)
    print(f"最高分/低分：{len(rows) - len(low)}/{len(rows)} 达标；"
          f"{len(low)} 个低于阈值。最低 5 个：")
    for r in rows[:5]:
        print(f"  {r['name']:<28s} best={r['best']:.3f} thr={r['threshold']:.2f} "
              f"@ {r['frame']} {r['pos']}")
    good = [r for r in rows if r["best"] >= r["threshold"] and r["best"] < 0.9]
    if good:
        print("刚过阈值（建议略降阈值或重裁）：")
        for r in good[:10]:
            print(f"  {r['name']:<28s} best={r['best']:.3f} thr={r['threshold']:.2f}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"frames": len(frames), "rows": rows}, f, ensure_ascii=False, indent=2)
        print(f"JSON: {args.json}")
    if args.strict and low:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
