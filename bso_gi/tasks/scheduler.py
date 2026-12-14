"""任务调度器：按 next_run 轮转，单任务失败不影响其它任务。

调度规则与 APC / ALAS 一致：
- 每个任务自己返回「下次什么时候再跑」；
- 任务抛异常 → 10 分钟后重试，并写错误日志 + 存档截图；
- 支持暂停、单次运行、指定任务运行；
- 所有事件通过回调抛给 GUI / CLI，便于进度显示。
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Optional

from .base import Task, TaskContext, TaskResult, Verb
from .common.ui import back_to_main

log = logging.getLogger(__name__)


@dataclass
class SchedulerEvent:
    kind: str  # start / finish / error / idle / stop
    task: str
    message: str = ""
    result: Optional[TaskResult] = None
    stats: dict = field(default_factory=dict)


class Scheduler:
    def __init__(
        self,
        tasks: list[Task],
        ctx_factory: Callable[[], TaskContext],
        on_event: Optional[Callable[[SchedulerEvent], None]] = None,
        gate: Optional[Callable[[], tuple[bool, str]]] = None,
    ):
        self.tasks = tasks
        self._ctx_factory = ctx_factory
        self.on_event = on_event
        # 门禁：返回 (能不能干活, 原因)。下载/更新中就该挡住所有任务。
        self.gate = gate
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._running_task: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._gate_checked_at = 0.0
        self._gate_result: Optional[tuple[bool, str]] = None

    # ── 控制 ────────────────────────────────────────────────────────────
    def start(self, run_once: bool = False) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._pause.clear()
        self._thread = threading.Thread(target=self._loop, args=(run_once,), daemon=True,
                                        name="BsoGI-scheduler")
        self._thread.start()

    def stop(self, timeout: float = 15.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def current_task(self) -> Optional[str]:
        return self._running_task

    # ── 主循环 ──────────────────────────────────────────────────────────
    def _loop(self, run_once: bool) -> None:
        ctx = self._ctx_factory()
        while not self._stop.is_set():
            if self._pause.is_set():
                time.sleep(0.5)
                continue

            # 门禁：游戏在下载/更新时，什么任务都别跑
            ok, why = self._check_gate()
            if not ok:
                self._emit(SchedulerEvent("gate", "", why))
                self._stop.wait(30.0)
                continue

            task = self._next_due()
            if task is None:
                if run_once:
                    break
                self._emit(SchedulerEvent("idle", "", "没有到点的任务"))
                # 睡到下一个任务到点（最长 60s，方便响应停止）
                wait = self._time_to_next() or 60.0
                self._stop.wait(min(60.0, max(1.0, wait)))
                continue

            self._run_task(task, ctx)
            if run_once and all(t.run_count > 0 for t in self.tasks if t.enabled):
                break
        self._emit(SchedulerEvent("stop", "", "调度器已停止"))

    def _check_gate(self) -> tuple[bool, str]:
        """门禁检查，结果缓存 20 秒（体积检测本身要几秒）。"""
        if self.gate is None:
            return True, ""
        now = time.time()
        if self._gate_result is not None and (now - self._gate_checked_at) < 20:
            return self._gate_result
        try:
            res = self.gate()
        except Exception as e:  # noqa: BLE001
            res = (True, f"门禁检测失败（{e}），先放行")
        self._gate_result = res
        self._gate_checked_at = now
        return res

    def _next_due(self) -> Optional[Task]:
        due = [t for t in self.tasks if t.due]
        if not due:
            return None
        due.sort(key=lambda t: t.next_run)
        return due[0]

    def _time_to_next(self) -> Optional[float]:
        upcoming = [t.next_run for t in self.tasks if t.enabled]
        if not upcoming:
            return None
        return min(upcoming) - time.time()

    def _run_task(self, task: Task, ctx: TaskContext) -> None:
        self._running_task = task.name
        self._emit(SchedulerEvent("start", task.name, f"开始 {task.label}"))
        t0 = time.time()
        try:
            # 每个任务开跑前先确保回到可操作状态
            back_to_main(ctx)
            result = task.run(ctx)
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc()
            log.error("任务 %s 异常: %s\n%s", task.name, e, tb)
            try:
                snap = ctx.snapshot(f"error-{task.name}")
            except Exception:  # noqa: BLE001
                snap = ""
            result = TaskResult.retry(600.0, f"异常: {e}")
            self._emit(SchedulerEvent("error", task.name, f"{e}（截图 {snap}）", result))

        elapsed = time.time() - t0
        task.schedule(result)
        self._running_task = None
        # _seconds 是给会话记录用的，不进任务自己的 stats
        stats = dict(result.stats or {})
        stats["_seconds"] = elapsed
        self._emit(
            SchedulerEvent(
                "finish",
                task.name,
                f"{result.verb.value} {result.message} ({elapsed:.0f}s)",
                result,
                stats=stats,
            )
        )

    def _emit(self, ev: SchedulerEvent) -> None:
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:  # noqa: BLE001
                log.exception("事件回调异常")
        if ev.kind != "idle":
            log.info("[%s] %s %s", ev.kind, ev.task, ev.message)

    # ── 查询 ────────────────────────────────────────────────────────────
    def status(self) -> list[dict]:
        return [t.to_dict() for t in self.tasks]

    def run_task_now(self, name: str) -> bool:
        for t in self.tasks:
            if t.name == name:
                t.next_run = 0.0
                return True
        return False
