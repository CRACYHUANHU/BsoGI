"""《日志自诊断》：扫最新 logs/BsoGI-*.log + logs/session.jsonl 的失败线索并关联快照。

用法: python tools/diagnose_logs.py [--limit 15] [--json report.json]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAIL_RE = re.compile(
    r"defer|\[没找到\]|\[未确认\]|\[流\]\s*(失败|未完成)|失败|超时|Traceback|ERROR|"
    r"\[兜底\]|\[中断\]|\[重试\]|RETRY", re.I)
TASK_RE = re.compile(r"一条龙\[([^\]]+)\]|\[([A-Za-z_][A-Za-z0-9_]*)\]\s*(?:开始|defer|done|error)|"
                     r"步骤\s+([A-Za-z0-9_]+)")


def scan_log(path: str, limit: int = 15) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:  # noqa: BLE001
        return out
    for i, line in enumerate(lines):
        if FAIL_RE.search(line):
            txt = line.strip()
            if not txt:
                continue
            m = TASK_RE.search(txt)
            task = m.group(1) or m.group(2) or m.group(3) if m else ""
            out.append({"file": os.path.basename(path), "line": i + 1,
                        "task": task or "", "text": txt[:260]})
    return out[-limit:]


def scan_session(path: str, limit: int = 15) -> list[dict]:
    out: list[dict] = []
    if not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if not FAIL_RE.search(line):
                    continue
                try:
                    obj = json.loads(line)
                    txt = json.dumps(obj, ensure_ascii=False)
                    task = str(obj.get("task") or obj.get("name") or "")
                except Exception:  # noqa: BLE001
                    txt = line.strip()
                    task = ""
                out.append({"file": "session.jsonl", "line": i + 1,
                            "task": task, "text": txt[:260]})
    except Exception:  # noqa: BLE001
        pass
    return out[-limit:]


def associated_frames(events: list[dict], limit: int = 8) -> list[dict]:
    frames = sorted(glob.glob(os.path.join(ROOT, "logs", "frames", "*.png")),
                    key=os.path.getmtime, reverse=True)
    tasks = {e.get("task", "").lower() for e in events if e.get("task")}
    out = []
    for fp in frames[:limit]:
        name = os.path.basename(fp).lower()
        matched = [t for t in tasks if t and t in name]
        out.append({"file": os.path.relpath(fp, ROOT),
                    "mtime": datetime.fromtimestamp(os.path.getmtime(fp)).strftime("%m-%d %H:%M:%S"),
                    "task": matched[0] if matched else ""})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("diagnose-logs")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)
    logdir = os.path.join(ROOT, "logs")
    logs = sorted(glob.glob(os.path.join(logdir, "BsoGI-*.log")),
                  key=os.path.getmtime, reverse=True)
    report = {"logs": [], "events": [], "snapshots": []}
    events: list[dict] = []
    for lp in logs[:2]:
        report["logs"].append(os.path.relpath(lp, ROOT))
        events += scan_log(lp, args.limit)
    events += scan_session(os.path.join(logdir, "session.jsonl"), args.limit)
    events = events[-args.limit:]
    snaps = associated_frames(events)
    report["events"] = events
    report["snapshots"] = snaps
    print("日志自诊断：")
    print("  日志：" + ", ".join(report["logs"]) + (" + logs/session.jsonl" if os.path.exists(
        os.path.join(logdir, "session.jsonl")) else ""))
    print(f"  最近失败/重试线索（{len(events)} 条）：")
    for e in events:
        tag = f"[{e['task']}] " if e["task"] else ""
        print(f"    {e['file']}:{e['line']} {tag}{e['text'][:180]}")
    print("  最近快照（用于重裁模板/回放）：")
    for s in snaps[:5]:
        print(f"    {s['mtime']} {s['file']} {('[task=' + s['task'] + ']') if s['task'] else ''}")
    # 汇总常见失败步骤
    counts: dict[str, int] = {}
    for e in events:
        m = re.search(r"步骤\s+([A-Za-z0-9_]+)", e["text"])
        key = m.group(1) if m else (e["task"] or "其它")
        counts[key] = counts.get(key, 0) + 1
    if counts:
        print("  失败步骤/任务汇总：" + ", ".join(
            f"{k}×{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:8]))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"JSON: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
