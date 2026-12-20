"""会话记录：把这次跑的都干了什么、结果如何，存成一份可回看的文件。

为什么需要：任务调度是长时间运行的，出问题时往往已经过去几小时。
日志是线性的，翻起来累；会话记录是**结构化的**——每个任务跑了多久、
什么结果、什么原因、带什么统计，一眼能看出来。

输出两处：
- 内存里的一份（给 GUI 显示最近 N 条）
- 磁盘上按天滚动的 JSONL（一行一条，方便事后过滤）

用法::

    store = SessionStore()
    store.record("self_check", "done", "输入有效", seconds=1.2, stats={...})
    store.recent(10)          # 最近 10 条
    store.summary()           # 各任务的统计
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Optional, Sequence

from .paths import LOG_DIR, ROOT  # 路径解析：源码=仓库根 / 冻结=exe 同级


@dataclass
class SessionRecord:
    task: str
    verb: str
    message: str
    seconds: float = 0.0
    at: float = field(default_factory=time.time)
    stats: dict[str, Any] = field(default_factory=dict)
    # ── 运行合同字段（新记录带；旧 JSONL 没有这些字段也能 load_today）──────
    run_id: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    reason: str = ""
    source: str = ""

    @property
    def when(self) -> str:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(self.at))


class SessionStore:
    """会话记录存储（线程安全）。"""

    def __init__(self, path: Optional[str] = None, keep: int = 500):
        self.path = path or os.path.join(LOG_DIR, "session.jsonl")
        self.keep = keep
        self._records: list[SessionRecord] = []
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)

    # ── 写 ──────────────────────────────────────────────────────────────
    def record(self, task: str, verb: str, message: str = "", seconds: float = 0.0,
               stats: Optional[dict] = None, *, run_id: str = "",
               started_at: float = 0.0, ended_at: float = 0.0,
               reason: str = "", source: str = "") -> SessionRecord:
        rec = SessionRecord(task=task, verb=verb, message=message,
                            seconds=round(seconds, 2), stats=stats or {},
                            run_id=run_id, started_at=started_at,
                            ended_at=ended_at, reason=reason, source=source)
        with self._lock:
            self._records.append(rec)
            if len(self._records) > self.keep:
                self._records = self._records[-self.keep:]
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
            except OSError:
                pass
        return rec

    # ── 读 ──────────────────────────────────────────────────────────────
    def recent(self, n: int = 20) -> list[SessionRecord]:
        with self._lock:
            return list(self._records[-n:])

    def all(self) -> list[SessionRecord]:
        with self._lock:
            return list(self._records)

    def summary(self) -> dict[str, dict]:
        """按任务汇总：跑了几次、成功几次、总耗时、平均耗时。"""
        with self._lock:
            recs = list(self._records)
        by_task: dict[str, list[SessionRecord]] = defaultdict(list)
        for r in recs:
            by_task[r.task].append(r)
        out: dict[str, dict] = {}
        for task, rows in by_task.items():
            verbs = Counter(r.verb for r in rows)
            total = sum(r.seconds for r in rows)
            out[task] = {
                "runs": len(rows),
                "verbs": dict(verbs),
                "total_s": round(total, 1),
                "avg_s": round(total / len(rows), 1) if rows else 0.0,
                "last": rows[-1].when if rows else "",
            }
        return out

    # ── 运行统计（今天 / 指定日期）───────────────────────────────────────
    def _read_day_from_disk(self, day: str) -> list[SessionRecord]:
        if not os.path.exists(self.path):
            return []
        out: list[SessionRecord] = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    at = d.get("at", 0)
                    try:
                        if time.strftime("%Y-%m-%d", time.localtime(float(at))) != day:
                            continue
                        out.append(SessionRecord(**d))
                    except (TypeError, ValueError, OverflowError, OSError):
                        continue
        except OSError:
            return []
        return out

    def today_records(self, day: Optional[str] = None) -> list[SessionRecord]:
        """某天的全部记录（默认今天）：以 JSONL 文件为准（跨进程完整），文件读不到时退回内存。"""
        target = day or time.strftime("%Y-%m-%d")
        disk = self._read_day_from_disk(target)
        if disk:
            return disk
        with self._lock:
            mem = list(self._records)
        out: list[SessionRecord] = []
        for r in mem:
            try:
                if time.strftime("%Y-%m-%d", time.localtime(r.at)) == target:
                    out.append(r)
            except (TypeError, ValueError, OverflowError, OSError):
                continue
        return out

    def stats_today(self, day: Optional[str] = None, *, top: int = 5) -> dict:
        """运行统计（默认今天）。

        分类是互斥的：``success``（verb=done）/ ``timeout``（reason=timeout）/
        ``cancelled``（reason=cancelled）/ ``failed``（其余非 done：retry/defer/skip）。
        返回键：day / runs / success / failed / timeout / cancelled / success_rate /
        total_seconds / avg_seconds / verbs / top_tasks（按次数再按耗时排，默认前 5）。
        """
        target = day or time.strftime("%Y-%m-%d")
        rows = self.today_records(target)
        runs = len(rows)
        success = failed = timeout = cancelled = 0
        total_seconds = 0.0
        verbs: Counter = Counter()
        by_task: dict[str, list[SessionRecord]] = defaultdict(list)
        for r in rows:
            verbs[str(r.verb)] += 1
            try:
                seconds = max(0.0, float(r.seconds or 0.0))
            except (TypeError, ValueError):
                seconds = 0.0
            total_seconds += seconds
            by_task[str(r.task)].append(r)
            reason = str(r.reason or "")
            if reason == "timeout":
                timeout += 1
            elif reason == "cancelled":
                cancelled += 1
            elif r.verb == "done":
                success += 1
            else:
                failed += 1
        top_tasks: list[dict] = []
        for task, task_rows in by_task.items():
            task_seconds = 0.0
            for x in task_rows:
                try:
                    task_seconds += max(0.0, float(x.seconds or 0.0))
                except (TypeError, ValueError):
                    pass
            top_tasks.append({
                "task": task,
                "runs": len(task_rows),
                "seconds": round(task_seconds, 2),
                "avg_seconds": round(task_seconds / len(task_rows), 2) if task_rows else 0.0,
                "last": task_rows[-1].when if task_rows else "",
            })
        top_tasks.sort(key=lambda d: (-int(d["runs"]), -float(d["seconds"]), str(d["task"])))
        if top and top > 0:
            top_tasks = top_tasks[:int(top)]
        return {
            "day": target,
            "runs": runs,
            "success": success,
            "failed": failed,
            "timeout": timeout,
            "cancelled": cancelled,
            "success_rate": round(success / runs, 3) if runs else 0.0,
            "total_seconds": round(total_seconds, 2),
            "avg_seconds": round(total_seconds / runs, 2) if runs else 0.0,
            "verbs": dict(verbs),
            "top_tasks": top_tasks,
        }

    def render_stats(self, stats: Optional[dict] = None) -> str:
        """把 stats_today() 排成可读文字（CLI / GUI 用）。"""
        s = stats if stats is not None else self.stats_today()
        lines = [
            f"运行统计（{s.get('day', '')}）",
            (f"次数 {s.get('runs', 0)} · 成功 {s.get('success', 0)} · 失败 {s.get('failed', 0)}"
             f" · 超时 {s.get('timeout', 0)} · 取消 {s.get('cancelled', 0)}"),
            (f"平均耗时 {float(s.get('avg_seconds', 0.0)):.2f}s"
             f" · 总耗时 {float(s.get('total_seconds', 0.0)):.1f}s"
             f" · 成功率 {float(s.get('success_rate', 0.0)) * 100:.0f}%"),
        ]
        top = s.get("top_tasks") or []
        if top:
            lines.append("Top 任务：")
            for i, d in enumerate(top, 1):
                lines.append(
                    f"  {i}. {d.get('task')}  {d.get('runs')} 次 / "
                    f"{float(d.get('seconds', 0.0)):.1f}s"
                    f"（平均 {float(d.get('avg_seconds', 0.0)):.1f}s）")
        else:
            lines.append("（这一天还没有运行记录）")
        return "\n".join(lines)

    def clear_memory(self) -> None:
        with self._lock:
            self._records.clear()

    def load_today(self) -> int:
        """把今天的 JSONL 读回内存（重启后恢复上下文）。"""
        if not os.path.exists(self.path):
            return 0
        today = time.strftime("%Y-%m-%d")
        n = 0
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    at = d.get("at", 0)
                    if time.strftime("%Y-%m-%d", time.localtime(at)) != today:
                        continue
                    self._records.append(SessionRecord(**d))
                    n += 1
        except OSError:
            return 0
        with self._lock:
            if len(self._records) > self.keep:
                self._records = self._records[-self.keep:]
        return n

    # ── 渲染 ────────────────────────────────────────────────────────────
    def render(self, n: int = 20) -> str:
        rows = self.recent(n)
        if not rows:
            return "（还没有运行记录）"
        lines = [f"{'时间':<15} {'任务':<20} {'结果':<8} {'耗时':>7}  说明"]
        for r in rows:
            lines.append(f"{r.when:<15} {r.task:<20} {r.verb:<8} {r.seconds:>6.1f}s  {r.message[:40]}")
        return "\n".join(lines)

    def render_summary(self) -> str:
        s = self.summary()
        if not s:
            return "（还没有运行记录）"
        lines = [f"{'任务':<24} {'次数':>4} {'总耗时':>8} {'平均':>7}  结果分布"]
        for task, d in sorted(s.items()):
            verbs = " ".join(f"{k}×{v}" for k, v in d["verbs"].items())
            lines.append(f"{task:<24} {d['runs']:>4} {d['total_s']:>7.1f}s {d['avg_s']:>6.1f}s  {verbs}")
        return "\n".join(lines)

    def export_csv(self, out_path: Optional[str] = None) -> str:
        return export_sessions("csv", out_path=out_path, path=self.path)

    def export_json(self, out_path: Optional[str] = None) -> str:
        return export_sessions("json", out_path=out_path, path=self.path)


EXPORT_FIELDS = ("run_id", "task", "source", "result", "started_at", "ended_at",
                 "seconds", "message", "reason")


def _fmt_ts(value: Any) -> str:
    try:
        ts = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def read_all_records(path: Optional[str] = None) -> list[dict[str, Any]]:
    """读 logs/session.jsonl 全部运行记录（坏行跳过）；旧记录缺字段给默认值。"""
    src = path or os.path.join(LOG_DIR, "session.jsonl")
    out: list[dict[str, Any]] = []
    if not os.path.exists(src):
        return out
    try:
        with open(src, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        return out
    return out


def export_sessions(fmt: str = "csv", out_path: Optional[str] = None,
                    path: Optional[str] = None) -> str:
    """把运行记录导出成 CSV 或 JSON；返回输出文件路径（默认 logs/exports/sessions-<时间>.<fmt>）。"""
    import csv

    fmt = str(fmt or "csv").lower()
    if fmt not in ("csv", "json"):
        raise ValueError("导出格式只支持 csv / json")
    rows: list[dict[str, Any]] = []
    for d in read_all_records(path):
        at = d.get("at")
        started = d.get("started_at") or at
        ended = d.get("ended_at") or (float(at) + float(d.get("seconds") or 0)
                                      if isinstance(at, (int, float)) else 0)
        item = {
            "run_id": str(d.get("run_id") or ""),
            "task": str(d.get("task") or ""),
            "source": str(d.get("source") or ""),
            "result": str(d.get("verb") or ""),
            "started_at": _fmt_ts(started),
            "ended_at": _fmt_ts(ended),
            "seconds": round(float(d.get("seconds") or 0), 2),
            "message": str(d.get("message") or ""),
            "reason": str(d.get("reason") or ""),
        }
        if not item["run_id"] and isinstance(at, (int, float)):
            item["started_at"] = _fmt_ts(at)
        rows.append(item)
    if out_path is None:
        out_dir = os.path.join(LOG_DIR, "exports")
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_path = os.path.join(out_dir, f"sessions-{stamp}.{fmt}")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if fmt == "json":
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
    else:
        with open(out_path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(EXPORT_FIELDS))
            w.writeheader()
            for r in rows:
                w.writerow(r)
    return out_path


def _main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI：``python -m bso_gi.session --stats``（今天的运行统计）。"""
    import argparse

    ap = argparse.ArgumentParser("bso_gi.session", description="会话记录 / 运行统计")
    ap.add_argument("--stats", action="store_true", help="打印今天的运行统计")
    ap.add_argument("--date", help="统计指定日期 YYYY-MM-DD（配合 --stats）")
    ap.add_argument("--json", action="store_true", help="统计以 JSON 输出")
    ap.add_argument("--path", help="session.jsonl 路径（默认 logs/session.jsonl）")
    ap.add_argument("--export", choices=("csv", "json"), help="把全部运行记录导出成 csv / json")
    ap.add_argument("--out", help="导出文件路径（配合 --export；默认 logs/exports/）")
    args = ap.parse_args(list(argv) if argv is not None else None)
    store = SessionStore(path=args.path)
    if args.export:
        print(export_sessions(args.export, out_path=args.out, path=args.path))
        return 0
    if args.stats or args.date:
        stats = store.stats_today(args.date)
        if args.json:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
        else:
            print(store.render_stats(stats))
        return 0
    print(store.render_summary())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
