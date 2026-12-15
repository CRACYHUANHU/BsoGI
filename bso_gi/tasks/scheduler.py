"""任务调度器：按 next_run 轮转，单任务失败不影响其它任务。

调度规则与 APC / ALAS 一致：
- 每个任务自己返回「下次什么时候再跑」；
- 任务抛异常 → 10 分钟后重试，并写错误日志 + 存档截图；
- 支持暂停、单次运行、指定任务运行；
- 所有事件通过回调抛给 GUI / CLI，便于进度显示。

**运行合同**（见 :func:`execute_task`，调度器和 :class:`~bso_gi.tasks.coordinator.TaskCoordinator` 共用）：
- 每次执行生成一个 RunId，``SchedulerEvent`` 的 start / error / finish 都带 ``run_id``、
  ``started_at``、``ended_at``、``source``；
- 取消：``stop()`` / :meth:`Scheduler.cancel_current` 置取消事件，``ctx.should_stop()`` 读同一来源；
- 暂停：``pause()`` 置暂停事件，任务内 ``ctx.sleep()`` / ``ctx.wait()`` 可被打断、暂停不计超时；
- 超时：单次执行超过 ``run_timeout``（默认 300s，可由任务配置 / 类属性覆盖）自动取消，
  结果按 ``retry``（``reason="timeout"``）处理；
- 异常：``retry`` + ``reason="exception:<类型>"``；取消：``reason="cancelled"``（任务若及时
  返回了自己的结果，保留它的 verb / message，只补 reason 与 ``partial=True``）。
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .base import DEFAULT_RUN_TIMEOUT, Task, TaskContext, TaskResult, Verb, new_run_id
from .common.ui import back_to_main

log = logging.getLogger(__name__)


@dataclass
class SchedulerEvent:
    """调度 / 协调器事件。

    kind：``start`` / ``finish`` / ``error`` / ``idle`` / ``stop`` / ``gate``
    （协调器还会发 ``window`` / ``pipeline_finish``）。
    ``finish`` 事件一定带 ``result``、``run_id``、``started_at``、``ended_at``、``source``。
    """

    kind: str
    task: str
    message: str = ""
    result: Optional[TaskResult] = None
    stats: dict = field(default_factory=dict)
    run_id: str = ""
    source: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0


def resolve_run_timeout(task: Optional[Task] = None, ctx: Any = None,
                        override: Optional[float] = None) -> float:
    """单次执行的最大超时（秒）；``0`` = 不限。

    优先级：显式 override → 任务配置 ``run_timeout`` → ``Task.run_timeout`` 类属性
    → ``ctx.run_timeout`` → 默认 :data:`~bso_gi.tasks.base.DEFAULT_RUN_TIMEOUT`（300s）。
    """
    candidates: list[Any] = [override]
    if task is not None:
        cfg = getattr(task, "config", None)
        if isinstance(cfg, dict) and "run_timeout" in cfg:
            candidates.append(cfg.get("run_timeout"))
        candidates.append(getattr(task, "run_timeout", None))
    if ctx is not None:
        candidates.append(getattr(ctx, "run_timeout", None))
    for value in candidates:
        if value is None:
            continue
        try:
            timeout = float(value)
        except (TypeError, ValueError):
            continue
        return max(0.0, timeout)
    return float(DEFAULT_RUN_TIMEOUT)


def _normalize_result(result: Any) -> TaskResult:
    """旧任务可能返回 None / 别的对象；统一成 TaskResult（不乱改旧行为）。"""
    if isinstance(result, TaskResult):
        return result
    if result is None:
        return TaskResult.done("")
    return TaskResult.done(str(result)[:200])


def execute_task(
    task: Task,
    ctx: TaskContext,
    *,
    run_id: str = "",
    source: str = "",
    cancel_event: Any = None,
    pause_event: Any = None,
    run_timeout: Optional[float] = None,
    on_event: Optional[Callable[[SchedulerEvent], None]] = None,
    prepare: Optional[Callable[[], None]] = None,
    grace: float = 2.0,
) -> TaskResult:
    """按运行合同执行一次任务（调度器 / 协调器共用）。

    - 生成 RunId，把取消 / 暂停事件、超时、run_id 绑到 TaskContext
      （``ctx.should_stop()`` 读的就是这个取消事件，同一来源）；
    - 在独立线程里跑 ``prepare()`` + ``task.run(ctx)``，本函数所在线程监控超时 / 取消；
    - 超时 → 取消任务 → 结果 ``retry``（``reason="timeout"``、``partial=True``）；
    - 外部取消 → 任务若在宽限期（``grace`` 秒）内返回，保留它的 verb / message 并补
      ``reason="cancelled"`` / ``partial=True``；否则放弃等待，返回 ``retry``（cancelled）；
    - 每次执行都发 ``start`` / ``finish`` 事件（异常时额外发 ``error``）。
    """
    run_id = run_id or new_run_id()
    started_at = time.time()
    timeout = resolve_run_timeout(task, ctx, run_timeout)
    run_cancel = threading.Event()
    if pause_event is None:
        pause_event = getattr(ctx, "pause_event", None)

    if hasattr(ctx, "attach_run"):
        try:
            ctx.attach_run(cancel_event=run_cancel, pause_event=pause_event,
                           run_timeout=timeout, run_id=run_id)
        except Exception:  # noqa: BLE001
            log.debug("attach_run 失败", exc_info=True)
    else:
        # 兼容只实现了一部分的假 ctx（测试里用）
        for attr, value in (("cancel_event", run_cancel), ("pause_event", pause_event),
                            ("run_timeout", timeout), ("run_id", run_id)):
            try:
                setattr(ctx, attr, value)
            except Exception:  # noqa: BLE001
                pass

    _emit_event(on_event, SchedulerEvent(
        "start", task.name, f"开始 {task.label}",
        run_id=run_id, source=source, started_at=started_at))

    box: dict[str, Any] = {}

    def worker() -> None:
        try:
            if prepare is not None:
                prepare()
            if run_cancel.is_set():
                box["result"] = TaskResult.retry(60.0, "已取消", reason="cancelled",
                                                 partial=True)
            else:
                box["result"] = task.run(ctx)
        except BaseException as e:  # noqa: BLE001  （含 AssertionError 等，都要兜住）
            box["error"] = e
            box["traceback"] = traceback.format_exc()

    th = threading.Thread(target=worker, daemon=True, name=f"BsoGI-run-{task.name}")
    t0 = time.monotonic()
    th.start()
    paused_at: Optional[float] = None
    paused_total = 0.0
    cancel_started: Optional[float] = None
    timed_out = False
    cancelled = False
    cancel_reason = ""
    abandoned = False

    while th.is_alive():
        now = time.monotonic()
        paused_now = bool(pause_event is not None and pause_event.is_set())
        if paused_now:
            if paused_at is None:
                paused_at = now
        elif paused_at is not None:
            paused_total += now - paused_at
            paused_at = None
        if cancel_started is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                cancel_reason = str(getattr(cancel_event, "reason", "") or "cancelled")
                cancel_started = now
                try:
                    ctx.cancel_reason = cancel_reason
                except Exception:  # noqa: BLE001
                    pass
                run_cancel.set()
            elif (not paused_now and timeout > 0
                  and (now - t0 - paused_total) >= timeout):
                timed_out = True
                cancel_reason = "timeout"
                cancel_started = now
                try:
                    ctx.cancel_reason = "timeout"
                except Exception:  # noqa: BLE001
                    pass
                run_cancel.set()
        elif now - cancel_started > grace:
            abandoned = True
            break
        th.join(0.02)
    ended_at = time.time()

    result: TaskResult
    if timed_out:
        result = TaskResult.retry(600.0, f"运行超时（{timeout:.0f}s）",
                                  reason="timeout", partial=True, run_id=run_id)
    elif cancelled:
        if "result" in box and not abandoned:
            result = _normalize_result(box.get("result"))
            result.reason = result.reason or cancel_reason or "cancelled"
            result.partial = True
        else:
            result = TaskResult.retry(60.0, "已取消",
                                      reason=cancel_reason or "cancelled",
                                      partial=True, run_id=run_id)
    elif "error" in box:
        e = box["error"]
        log.error("任务 %s 异常: %s\n%s", task.name, e, box.get("traceback", ""))
        snap = ""
        try:
            snap = ctx.snapshot(f"error-{task.name}")
        except Exception:  # noqa: BLE001
            snap = ""
        result = TaskResult.retry(600.0, f"异常: {e}",
                                  reason=f"exception:{type(e).__name__}", run_id=run_id)
        _emit_event(on_event, SchedulerEvent(
            "error", task.name, f"{e}（截图 {snap}）", result,
            run_id=run_id, source=source, started_at=started_at, ended_at=ended_at))
    else:
        result = _normalize_result(box.get("result"))

    result.run_id = run_id
    elapsed = ended_at - started_at
    stats = dict(result.stats or {})
    stats["_seconds"] = round(elapsed, 2)
    if abandoned:
        stats["_abandoned"] = True
    _emit_event(on_event, SchedulerEvent(
        "finish", task.name, f"{result.verb.value} {result.message} ({elapsed:.0f}s)",
        result, stats=stats, run_id=run_id, source=source,
        started_at=started_at, ended_at=ended_at))
    return result


def _emit_event(on_event: Optional[Callable[[SchedulerEvent], None]],
                ev: SchedulerEvent) -> None:
    if on_event is not None:
        try:
            on_event(ev)
        except Exception:  # noqa: BLE001
            log.exception("事件回调异常")
    if ev.kind != "idle":
        log.info("[%s] %s %s", ev.kind, ev.task, ev.message)


class Scheduler:
    def __init__(
        self,
        tasks: list[Task],
        ctx_factory: Callable[[], TaskContext],
        on_event: Optional[Callable[[SchedulerEvent], None]] = None,
        gate: Optional[Callable[[], tuple[bool, str]]] = None,
        *,
        source: str = "scheduler",
    ):
        self.tasks = tasks
        self._ctx_factory = ctx_factory
        self.on_event = on_event
        # 门禁：返回 (能不能干活, 原因)。下载/更新中就该挡住所有任务。
        self.gate = gate
        self.source = source
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._running_task: Optional[str] = None
        self._running_run_id: Optional[str] = None
        self._current_cancel: Optional[threading.Event] = None
        self._lock = threading.RLock()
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
        # 取消正在跑的任务（ctx.should_stop 会立刻变 True）
        self.cancel_current("cancelled")
        if self._thread:
            self._thread.join(timeout=timeout)

    def cancel_current(self, reason: str = "cancelled") -> bool:
        """取消当前正在执行的任务（不影响调度器继续排期其它任务）。"""
        with self._lock:
            ev = self._current_cancel
        if ev is None:
            return False
        try:
            ev.reason = str(reason)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        ev.set()
        return True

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

    @property
    def current_run_id(self) -> Optional[str]:
        return self._running_run_id

    # ── 主循环 ──────────────────────────────────────────────────────────
    def _loop(self, run_once: bool) -> None:
        ctx = self._ctx_factory()
        while not self._stop.is_set():
            if self._pause.is_set():
                self._stop.wait(0.25)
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
        run_id = new_run_id()
        cancel = threading.Event()
        with self._lock:
            self._running_task = task.name
            self._running_run_id = run_id
            self._current_cancel = cancel
        try:
            result = execute_task(
                task, ctx, run_id=run_id, source=self.source,
                cancel_event=cancel, pause_event=self._pause,
                on_event=self.on_event,
                prepare=lambda: back_to_main(ctx),
            )
            task.schedule(result)
        finally:
            with self._lock:
                self._current_cancel = None
                self._running_task = None
                self._running_run_id = None

    def _emit(self, ev: SchedulerEvent) -> None:
        _emit_event(self.on_event, ev)

    # ── 查询 ────────────────────────────────────────────────────────────
    def status(self) -> list[dict]:
        return [t.to_dict() for t in self.tasks]

    def run_task_now(self, name: str) -> bool:
        for t in self.tasks:
            if t.name == name:
                t.next_run = 0.0
                return True
        return False
