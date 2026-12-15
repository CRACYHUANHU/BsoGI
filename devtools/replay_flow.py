"""《真实帧回放装置》：把 flow YAML 的每一步 recognize / action / expect 在真实帧上扫描。

输入：configs/flows/*.yaml + 真实截图/录屏抽帧（logs/frames、logs/lead_*.png、logs/rec/v3..v5）。
输出：
  - 每步模板在哪些帧命中（得分/坐标）、哪步在任何帧都没命中、哪个 expect 在任何帧都看不到目标；
  - 阈值扫描：每步模板的最高分 vs anchors 阈值（像 0.815 < 0.85 会直接标 LOW）；
  - OCR 目标在抽样帧上的命中文本；action=click 时按识别中心给出潜在点击坐标。

用法:
    python tools/replay_flow.py [--quick] [--max-frames N] [--ocr-frames N] [--json report.json]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from devtools.frame_scan import (collect_color_specs, collect_frames,  # noqa: E402
                               collect_ocr_specs, collect_template_names,
                               load_anchors, match_template, ocr_spec_hit)

FLOWS_DIR = os.path.join(ROOT, "configs", "flows")


def scan_template(name: str, frames: list[str], anchors: dict):
    a = anchors.get(name) or {}
    thr = float(a.get("threshold", 0.82))
    best, best_frame, best_pos, hits = -1.0, "", None, []
    for fp in frames:
        score, pos = match_template(name, fp, threshold=thr)
        if score is None:
            continue
        if score > best:
            best, best_frame, best_pos = score, fp, pos
        if score >= thr:
            hits.append({"frame": os.path.relpath(fp, ROOT), "score": round(score, 3), "pos": pos})
    return {"name": name, "threshold": thr, "best": round(best, 3),
            "best_frame": os.path.relpath(best_frame, ROOT) if best_frame else "",
            "best_pos": best_pos, "hits": hits, "low": best < thr}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("replay-flow")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--ocr-frames", type=int, default=None)
    ap.add_argument("--flows", default="", help="逗号分隔的 flow 文件名，默认全部")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)
    frames = collect_frames(quick=args.quick, max_frames=args.max_frames)
    anchors = load_anchors()
    # 模板/颜色在全部真实帧上扫；OCR 抽帧：quick 优先 logs/real 新截图 + 少量代表帧，
    # full 默认抽 60 帧（可用 --ocr-frames 调整）
    if args.ocr_frames:
        ocr_frames = frames[:max(1, int(args.ocr_frames))]
    elif args.quick:
        real_frames = [f for f in frames if os.sep + "real" + os.sep in f]
        snap_frames = [f for f in frames if os.sep + "frames" + os.sep in f]
        ocr_frames = real_frames + snap_frames + frames[:3]
        seen = set()
        ocr_frames = [f for f in ocr_frames if not (f in seen or seen.add(f))]
    else:
        ocr_frames = frames[:60]
    flows = [f for f in sorted(glob.glob(os.path.join(FLOWS_DIR, "*.yaml")))
             if not os.path.basename(f).startswith("_")]
    if args.flows:
        want = {x.strip() for x in args.flows.split(",") if x.strip()}
        flows = [f for f in flows if os.path.basename(f) in want or
                 os.path.splitext(os.path.basename(f))[0] in want]
    report: dict = {"frames": len(frames), "ocr_frames": len(ocr_frames), "flows": {}}
    tcache: dict[tuple[str, str], tuple] = {}
    print(f"真实帧回放：{len(flows)} 个 flow × {len(frames)} 帧（OCR 抽样 {len(ocr_frames)} 帧）")

    def scan_tpl(name: str, fps: list[str]):
        key = (name, ",".join(fps))
        if key not in tcache:
            tcache[key] = scan_template(name, fps, anchors)
        return tcache[key]

    all_low, all_unseen, all_expect_unseen = [], [], []
    for fp in flows:
        try:
            from bso_gi.flow import load_flow
            flow = load_flow(fp)
        except Exception as e:  # noqa: BLE001
            print(f"\n[LOAD-FAIL] {os.path.basename(fp)}: {e}")
            continue
        print(f"\n=== {os.path.basename(fp)} ({flow.name}) ===")
        f_report = {"steps": [], "interrupts": [i.id for i in flow.interrupts]}
        for step in flow.steps:
            rec_tpls = collect_template_names(step.recognize)
            exp_tpls = collect_template_names(step.expect) if step.expect else []
            rec_ocr = collect_ocr_specs(step.recognize)
            exp_ocr = collect_ocr_specs(step.expect) if step.expect else []
            rec_color = collect_color_specs(step.recognize)
            exp_color = collect_color_specs(step.expect) if step.expect else []
            rec_scan = [scan_tpl(n, frames) for n in dict.fromkeys(rec_tpls)]
            exp_scan = [scan_tpl(n, frames) for n in dict.fromkeys(exp_tpls)]
            rec_hits = {r["name"]: r["hits"] for r in rec_scan if r["hits"]}
            is_always = str((step.recognize or {}).get("type") or "") == "always"
            seen_any = bool(rec_hits) or is_always
            ocr_hits = []
            for spec in rec_ocr:
                for ofp in ocr_frames:
                    hit = ocr_spec_hit(spec, ofp)
                    if hit:
                        seen_any = True
                        ocr_hits.append(hit)
                        break
            color_hits = []
            for spec in rec_color:
                for ofp in frames:
                    try:
                        import cv2 as _cv2
                        from bso_gi.capture.frame import Frame as _Frame
                        from bso_gi.vision.color import find_color as _find_color
                        _im = _cv2.imread(ofp)
                        if _im is None:
                            continue
                        _ms = _find_color(_Frame(image=_im), spec, max_results=5)
                        if _ms:
                            seen_any = True
                            color_hits.append({"frame": os.path.relpath(ofp, ROOT),
                                               "spec": spec.get("name") or "color",
                                               "count": len(_ms),
                                               "best": round(float(_ms[0].score), 3)})
                            break
                    except Exception:  # noqa: BLE001
                        pass
            click_xy = None
            if str((step.action or {}).get("type") or "") == "click":
                for r in rec_scan:
                    if r["hits"]:
                        click_xy = r["hits"][0]["pos"]
                        break
                if click_xy is None and ocr_hits and ocr_hits[0].get("box"):
                    b = ocr_hits[0]["box"]
                    click_xy = (b[0] + b[2] // 2, b[1] + b[3] // 2)
            exp_seen = False
            exp_alt_hit = False
            exp_hits = {r["name"]: r["hits"] for r in exp_scan if r["hits"]}
            if exp_hits:
                exp_seen = True
            for spec in exp_ocr:
                for ofp in ocr_frames:
                    if ocr_spec_hit(spec, ofp):
                        exp_seen = True
                        exp_alt_hit = True
                        break
                if exp_seen:
                    break
            for spec in exp_color:
                for ofp in ocr_frames:
                    try:
                        import cv2 as _cv2
                        from bso_gi.capture.frame import Frame as _Frame
                        from bso_gi.vision.color import find_color as _find_color
                        _im = _cv2.imread(ofp)
                        if _im is not None and _find_color(_Frame(image=_im), spec, max_results=3):
                            exp_seen = True
                            exp_alt_hit = True
                            break
                    except Exception:  # noqa: BLE001
                        pass
                if exp_seen:
                    break
            srow = {
                "id": step.id, "recognize_templates": rec_scan,
                "expect_templates": exp_scan, "ocr_hits": ocr_hits,
                "color_hits": color_hits,
                "click": click_xy, "recognize_seen": seen_any,
                "expect_seen": exp_seen if (exp_scan or exp_ocr or exp_color) else None,
                "stats_key": step.stats_key,
            }
            f_report["steps"].append(srow)
            bits = []
            for r in rec_scan:
                bits.append(f"{r['name']} best={r['best']:.3f}/{r['threshold']:.2f}"
                            f"@{os.path.basename(r['best_frame'])}")
            if rec_ocr and not rec_scan:
                bits.append("ocr=" + " / ".join(
                    (s.get("keywords") or [s.get("regex") or ""])[0]
                    if isinstance((s.get("keywords") or [s.get("regex") or ""])[0], str)
                    else str((s.get("keywords") or [s.get("regex") or ""])[0])
                    for s in rec_ocr))
            if is_always:
                bits.insert(0, "always")
            print(f"  step {step.id:<16s} action={str((step.action or {}).get('type')):<9s}"
                  f" recognize={'命中' if seen_any else '[未见]'} "
                  + " ; ".join(bits)[:150])
            if ocr_hits:
                print(f"      OCR 样本命中: {ocr_hits[0].get('text')!r} "
                      f"conf={ocr_hits[0].get('confidence')} box={ocr_hits[0].get('box')}")
            if click_xy:
                print(f"      潜在点击坐标: {click_xy}")
            if not seen_any:
                all_unseen.append(f"{flow.name}:{step.id}")
            # 模板只是参考不是判决：该步骤 OCR/颜色通道已成立时，不报模板低分假警
            for r in rec_scan:
                if r["low"] and not (ocr_hits or color_hits):
                    all_low.append({"flow": flow.name, "step": step.id, **r})
                    print(f"      [LOW] {r['name']} best={r['best']:.3f} < {r['threshold']:.2f}"
                          f" @ {r['best_frame']} {r['best_pos']}（无 OCR/颜色替代命中）")
            for r in exp_scan:
                if r["low"] and not exp_alt_hit:
                    all_low.append({"flow": flow.name, "step": step.id, **r})
                    print(f"      [LOW] {r['name']} best={r['best']:.3f} < {r['threshold']:.2f}"
                          f" @ {r['best_frame']} {r['best_pos']}（expect 无 OCR/颜色替代命中）")
            if exp_scan or exp_ocr or exp_color:
                if not exp_seen:
                    all_expect_unseen.append(f"{flow.name}:{step.id}")
                    print("      [EXPECT 未见] 扫描帧里没有任何 expect 目标")
                elif exp_scan:
                    print("      expect 命中: " + ", ".join(
                        f"{r['name']}×{len(r['hits'])}" for r in exp_scan if r["hits"]))
        report["flows"][flow.name] = f_report
    print("\n" + "=" * 70)
    # 颜色应用探针（真实帧）：宝箱亮块
    try:
        import cv2 as _cv2
        from bso_gi.tasks.builtin.activity_daily import milestone_color_points
        _probe = []
        for _fp in frames:
            _im = _cv2.imread(_fp)
            if _im is None:
                continue
            _pts = milestone_color_points(_im)
            if _pts:
                _probe.append({"frame": os.path.relpath(_fp, ROOT),
                               "count": len(_pts),
                               "centers": [[p[1], p[2]] for p in _pts[:5]]})
        report["color_probes"] = {"milestone_lit_frames": len(_probe), "milestone_lit": _probe[:20]}
        print(f"颜色探针：宝箱亮块在 {len(_probe)} 帧有候选；例："
              + (", ".join(f"{os.path.basename(p['frame'])}×{p['count']}" for p in _probe[:5])
                 if _probe else "无"))
    except Exception as _e:  # noqa: BLE001
        print(f"颜色探针异常: {_e}")
    report["gaps"] = {"unseen_recognize": all_unseen, "expect_unseen": all_expect_unseen,
                      "low_templates": all_low}
    print(f"阈值扫描低分模板 {len(all_low)} 项；任何帧都未见 recognize 的步骤 {len(all_unseen)} 个；"
          f"expect 永远看不到目标的步骤 {len(all_expect_unseen)} 个")
    if all_low:
        seen = {}
        for x in all_low:
            seen.setdefault(x["name"], x)
        print("低分模板（最高分 < anchors 阈值）：")
        for name, x in sorted(seen.items(), key=lambda kv: kv[1]["best"])[:20]:
            print(f"  {name:<28s} best={x['best']:.3f} thr={x['threshold']:.2f} "
                  f"flow={x['flow']}:{x['step']} → 重裁或降阈值/改 OCR")
    if all_unseen:
        print("未见命中的步骤：" + ", ".join(all_unseen[:20]))
    if all_expect_unseen:
        print("expect 未见目标的步骤：" + ", ".join(all_expect_unseen[:20]))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"JSON: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
