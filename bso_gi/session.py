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
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
        self.path = path or os.path.join(ROOT, "logs", "session.jsonl")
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
