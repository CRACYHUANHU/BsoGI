"""TaskCoordinator：全进程唯一的任务运行入口。

把「谁在跑、跑到哪、被谁停止」收口到一个协调器里：

- **同一时间只允许一个活动任务**（``run_pipeline`` 的顺序执行算一个活动 job）；
  并发提交会被拒绝并给出原因（``last_error``）；
- 内部持有一个 :class:`~bso_gi.app.App` 实例做运行环境（窗口 / 抓图 / 帧缓冲 / 输入）。
  App 只建「运行环境」，不建它自己的调度器；窗口消失时释放旧 App，等窗口出现后重建；
- 每次任务执行都走 :func:`~bso_gi.tasks.scheduler.execute_task`：
  RunId、取消 / 暂停 / 超时（默认 300s，超时按 retry）、统一结果记录写 session；
- 对外 API：

    ==================================  ======================================================
    ``run(task_name, source=)``         单个任务立即跑一次 → 返回 RunId（被拒绝返回 None）
    ``run_once(tasks=None, source=)``   所有启用任务（或指定任务列表）各跑一次
    ``run_pipeline(tasks, source=, stop_on_failure=False, after_action="")``
                                        按给定顺序各跑一次（任务名或 Task 实例；失败默认继续，
                                        stop_on_failure=True 第一个非 done 就停；取消即停；
                                        after_action："" / "stop" / "wait"，结束时执行）
    ``start_resident(source=)``         常驻模式：按各任务的 interval 轮转（调度器语义）
    ``stop()`` / ``pause()`` / ``resume()``   停止（取消当前 + 停常驻 + 释放环境）/ 暂停 / 恢复
    ``snapshot()``                      当前状态 / 任务 / 进度 / 上次结果（version 单调递增）
    ``add_listener(cb)``                事件回调（SchedulerEvent：start/error/finish/
                                        pipeline_finish/after_action/window）
    ``wait_idle(timeout)``              等当前任务 / 队列清空
    ==================================  ======================================================

状态：``idle`` / ``running`` / ``paused`` / ``stopping``。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from .base import Task, TaskResult, Verb, new_run_id
from .scheduler import SchedulerEvent, execute_task

log = logging.getLogger(__name__)

#: 不需要游戏窗口 / App 运行环境就能跑的任务（按名字兜底；任务类也可写 ``needs_window = False``）。
#: ``open_game`` 就是用来拉起游戏 / 等窗口的——没窗口时不能先要求 App，否则一条龙第一步就死。
_WINDOWLESS_TASK_NAMES = ("open_game",)
#: 这些任务要处理「游戏还没就绪」的画面（更新弹窗 / 重启提示），不先等就绪
_READY_GATE_EXEMPT = ("game_update",)

#: screen_state 里算「还没进游戏」的状态（标题 / 加载 / 未知）；其它（main_hud、home_*、menu、mail…）算就绪
_GAME_UNREADY_STATES = ("title", "loading", "unknown")
#: 标题画面「开始旅程」OCR 关键词（与 launcher 保持一致）
_START_JOURNEY_TEXTS = ("开始旅程", "始旅程", "開始旅程")


def _route_continue() -> bool:
    """热键回调：通知大世界路线执行器从闪光暂停点继续。"""
    try:
        from .routes import request_route_continue

        return request_route_continue()
    except Exception:  # noqa: BLE001
        log.warning("发送「继续路线」指令失败", exc_info=True)
        return False


# ── 默认依赖（测试可注入）────────────────────────────────────────────────────
def _default_app_factory():
    from ..app import App

    return App()


def _default_task_factory(name: str) -> Task:
    from ..config import load_task_config
    from .registry import all_tasks

    reg = all_tasks()
    if name not in reg:
        raise KeyError(f"未知任务: {name}")
    return reg[name](load_task_config(name))


def _default_tasks_provider(config: Any) -> list[Task]:
    from .registry import build_tasks

    return build_tasks(config)


def _default_prepare(ctx: Any) -> None:
    """每个任务开跑前确保回到可操作状态（沿用旧调度器的 back_to_main）。"""
    try:
        from .common.ui import back_to_main

        back_to_main(ctx)
    except Exception:  # noqa: BLE001
        log.debug("back_to_main 失败（忽略）", exc_info=True)


@dataclass
class _Job:
    kind: str                      # run / pipeline / once / resident
    tasks: list[Task]
    source: str = "manual"
    job_id: str = field(default_factory=new_run_id)
    #: 一条龙（pipeline / once）：第一个非 done 的任务就停（on_failure=stop）
    stop_on_failure: bool = False
    #: 一条龙结束后的动作：""=什么都不做 / "stop"=停掉常驻并清空 / "wait"=等当前任务结束
    after_action: str = ""


class TaskCoordinator:
    """见模块 docstring。线程安全；所有对外的 ``run*`` / ``stop`` / ``pause`` / ``resume`` 可跨线程调用。"""

    def __init__(
        self,
        *,
        app_factory: Optional[Callable[[], Any]] = None,
        task_factory: Optional[Callable[[str], Task]] = None,
        tasks_provider: Optional[Callable[[Any], list[Task]]] = None,
        on_event: Optional[Callable[[SchedulerEvent], None]] = None,
        session: Any = None,
        prepare: Optional[Callable[[Any], None]] = None,
        resident_retry_delay: float = 2.0,
        notifier: Any = None,
        game_ready_timeout: float = 180.0,
        game_ready_poll: float = 2.0,
        game_ready_detector: Optional[Callable[[Any], Any]] = None,
        game_ready_click_title: bool = True,
        game_ready_defer_seconds: float = 120.0,
        recovery_policy: Any = None,
    ):
        self._app_factory = app_factory or _default_app_factory
        self._task_factory = task_factory or _default_task_factory
        self._tasks_provider = tasks_provider or _default_tasks_provider
        self._prepare = _default_prepare if prepare is None else prepare
        self._session_override = session
        #: 需要窗口的任务开跑前，先确认游戏已进入屏幕（title/loading/unknown 不算就绪）
        self.game_ready_timeout = max(0.0, float(game_ready_timeout))
        self.game_ready_poll = max(0.05, float(game_ready_poll))
        self.game_ready_detector = game_ready_detector
        self.game_ready_click_title = bool(game_ready_click_title)
        self.game_ready_defer_seconds = max(1.0, float(game_ready_defer_seconds))
        #: 通知中心（Notifier）；None = 进程级默认（bso_gi.notify.get_notifier()）
        self._notifier = notifier
        #: 恢复策略（bso_gi.recovery.RecoveryPolicy）；None = 读 configs/app.yaml 的 recovery 段
        self._recovery_policy = recovery_policy
        self._recovery_ctx = None
        self._listeners: list[Callable[[SchedulerEvent], None]] = []
        if on_event is not None:
            self._listeners.append(on_event)
        self.resident_retry_delay = float(resident_retry_delay or 2.0)

        self._cond = threading.Condition(threading.RLock())
        self._pending: deque[_Job] = deque()
        self._active: Optional[_Job] = None
        self._resident = False
        self._resident_tasks: list[Task] = []
        self._resident_source = "resident"
        self._resident_err_at = 0.0
        self._pause_event = threading.Event()
        self._active_cancel: Optional[threading.Event] = None
        self._stop_in_progress = False
        self._release_after_job = False
        self._version = 0
        # 状态快照字段
        self._current_task = ""
        self._current_run_id = ""
        self._current_source = ""
        self._current_started_at = 0.0
        self._current_started_mono = 0.0
        self._progress: dict[str, Any] = {}
        self._last_progress: dict[str, Any] = {}
        self._last_result: Optional[TaskResult] = None
        self._last_task = ""
        self._last_run_id = ""
        self._last_reason = ""
        self._last_source = ""
        self._last_error = ""
        self._last_finished_at = 0.0
        self._app: Any = None
        #: 可选的识别结果可视化回调（GUI 接 Overlay）；None = 不发布
        self.on_recognition: Optional[Callable[[dict], None]] = None
        self._session_cache: Any = None
        self._thread: Optional[threading.Thread] = None
        self._shutdown = False

    # ── 事件 / 查询 ──────────────────────────────────────────────────────
    def add_listener(self, cb: Callable[[SchedulerEvent], None]) -> None:
        with self._cond:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[SchedulerEvent], None]) -> None:
        with self._cond:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _emit(self, ev: SchedulerEvent) -> None:
        with self._cond:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(ev)
            except Exception:  # noqa: BLE001
                log.exception("协调器事件回调异常")
        if ev.kind in ("error", "window"):
            log.warning("[coord] %s %s %s", ev.kind, ev.task, ev.message)
        elif ev.kind != "idle":
            log.info("[coord] %s %s %s", ev.kind, ev.task, ev.message)
        # 可观测性：事件 → 通知摘要（按 app.yaml notify.enabled / notify.events 过滤；异常全吞）
        try:
            from ..notify import notify_coordinator_event
            notify_coordinator_event(ev, notifier=self._notifier)
        except Exception:  # noqa: BLE001
            pass

    def _bump_locked(self) -> None:
        self._version += 1

    def _state_locked(self) -> str:
        if self._stop_in_progress:
            return "stopping"
        if self._pause_event.is_set():
            return "paused"
        if self._active is not None or self._pending:
            return "running"
        return "idle"

    @property
    def last_error(self) -> str:
        with self._cond:
            return self._last_error

    @property
    def current_task(self) -> str:
        with self._cond:
            return self._current_task if self._active is not None else ""

    @property
    def current_run_id(self) -> str:
        with self._cond:
            return self._current_run_id if self._active is not None else ""

    @property
    def last_result(self) -> Optional[TaskResult]:
        with self._cond:
            return self._last_result

    @property
    def state(self) -> str:
        with self._cond:
            return self._state_locked()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    @property
    def resident(self) -> bool:
        with self._cond:
            return self._resident

    @property
    def app(self) -> Any:
        with self._cond:
            return self._app

    def snapshot(self) -> dict[str, Any]:
        """当前状态 / 当前任务 / 进度 / 上次结果（含单调递增的 version）。"""
        with self._cond:
            active = self._active
            elapsed = 0.0
            if active is not None and self._current_started_mono:
                elapsed = max(0.0, time.monotonic() - self._current_started_mono)
            progress = self._progress if (active is not None and self._progress) else self._last_progress
            return {
                "state": self._state_locked(),
                "version": self._version,
                "resident": bool(self._resident),
                "paused": bool(self._pause_event.is_set()),
                "current_task": self._current_task if active is not None else "",
                "current_run_id": self._current_run_id if active is not None else "",
                "current_source": self._current_source if active is not None else "",
                "elapsed": round(elapsed, 3),
                "progress": dict(progress or {}),
                "queued": [j.job_id for j in self._pending],
                "last_task": self._last_task,
                "last_run_id": self._last_run_id,
                "last_result": self._last_result.to_dict() if self._last_result is not None else None,
                "last_reason": self._last_reason,
                "last_source": self._last_source,
                "last_error": self._last_error,
                "last_finished_at": self._last_finished_at,
                "resident_tasks": ([getattr(t, "name", "") for t in self._resident_tasks]
                                   if self._resident else []),
            }

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        """等当前任务与队列清空；超时返回 False。"""
        deadline = None if timeout is None else time.time() + float(timeout)
        with self._cond:
            while self._active is not None or self._pending or self._stop_in_progress:
                if deadline is not None:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        return False
                    self._cond.wait(min(0.05, remaining))
                else:
                    self._cond.wait(0.1)
            return True

    # ── 任务解析 / 入队 ──────────────────────────────────────────────────
    def _resolve_task(self, item: Any) -> Task:
        if isinstance(item, Task):
            return item
        name = str(item or "").strip()
        if not name:
            raise ValueError("任务名为空")
        task = self._task_factory(name)
        if not isinstance(task, Task):
            raise TypeError(f"task_factory 返回的不是 Task: {name}")
        return task

    def _app_config(self) -> Any:
        with self._cond:
            app = self._app
        cfg = getattr(app, "config", None) if app is not None else None
        if cfg is not None:
            return cfg
        try:
            from ..config import AppConfig

            return AppConfig.load()
        except Exception:  # noqa: BLE001
            return None

    def _fail(self, message: str) -> None:
        with self._cond:
            self._last_error = str(message)
            self._bump_locked()
            self._cond.notify_all()

    def _enqueue(self, job: _Job) -> Optional[str]:
        with self._cond:
            if self._shutdown:
                self._last_error = "协调器已关闭"
                return None
            if self._pause_event.is_set():
                self._last_error = "已暂停（先 resume 再提交任务）"
                return None
            if self._stop_in_progress or self._active is not None or self._pending:
                who = self._current_task or (self._pending[0].tasks[0].name
                                             if self._pending and self._pending[0].tasks else "")
                self._last_error = (
                    f"忙：正在运行 {who or '其它任务'}（全进程同一时间只允许一个任务）")
                self._bump_locked()
                return None
            self._pending.append(job)
            self._last_error = ""
            self._bump_locked()
            self._cond.notify_all()
            self._ensure_thread_locked()
            return job.job_id

    def _ensure_thread_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._worker_loop, daemon=True,
                                            name="BsoGI-coordinator")
            self._thread.start()

    # ── 对外 API ────────────────────────────────────────────────────────
    def run(self, task_name: str, *, source: str = "manual") -> Optional[str]:
        """单个任务立即跑一次。成功入队返回 RunId；被拒绝返回 None（原因见 last_error）。"""
        try:
            task = self._resolve_task(task_name)
        except Exception as e:  # noqa: BLE001
            self._fail(f"任务不存在或创建失败: {e}")
            return None
        return self._enqueue(_Job(kind="run", tasks=[task], source=source))

    def _with_global_tasks(self, names: list) -> list:
        """全局前置/收尾任务（隐藏，不在一条龙列表里显示）自动串进流水线。"""
        try:
            from .registry import all_tasks as _all
            reg = _all()
        except Exception:  # noqa: BLE001
            return names
        out = list(names)
        if not all(isinstance(n, str) and n in reg for n in out):
            return names
        if "open_game" in out:
            i = out.index("open_game")
            add = [g for g in ("game_update", "self_check") if g in reg and g not in out]
            out[i + 1:i + 1] = add
        if "menu_roundtrip" in reg and "menu_roundtrip" not in out and len(out) > 1:
            out.append("menu_roundtrip")
        return out

    def run_pipeline(self, task_names: Sequence[Any], *, source: str = "pipeline",
                     stop_on_failure: bool = False,
                     after_action: str = "") -> Optional[str]:
        """按给定顺序各跑一次。``task_names`` 里的条目可以是任务名或 Task 实例。

        - ``stop_on_failure=True``：第一个非 ``done`` 的任务就停（on_failure=stop）；
          默认 False = 失败继续（旧行为）。
        - ``after_action``：整条流水线结束后的动作（对应用一条龙 v2 的 after_action）：
          ``""`` = 什么都不做；``"stop"`` = 停掉常驻 / 清空队列并释放运行环境；
          ``"wait"`` = 等当前任务结束（当前流水线结束时即 idle，不额外停常驻）。
        成功返回 job id，被拒绝返回 None（原因见 ``last_error``）。
        """
        action = str(after_action or "").strip().lower()
        if action not in ("", "stop", "wait"):
            self._fail(f"after_action 只能是 '' / stop / wait，实际 {after_action!r}")
            return None
        names = list(task_names or [])
        if not names:
            self._fail("任务列表为空")
            return None
        names = self._with_global_tasks(names)
        try:
            tasks = [self._resolve_task(x) for x in names]
        except Exception as e:  # noqa: BLE001
            self._fail(f"任务列表里有无效任务: {e}")
            return None
        return self._enqueue(_Job(kind="pipeline", tasks=tasks, source=source,
                                  stop_on_failure=bool(stop_on_failure),
                                  after_action=action))

    def run_once(self, tasks: Optional[Sequence[Any]] = None, *,
                 source: str = "once") -> Optional[str]:
        """所有启用任务（或指定任务列表）各跑一次。"""
        try:
            if tasks is None:
                resolved = list(self._tasks_provider(self._app_config()))
            else:
                resolved = [self._resolve_task(x) for x in tasks]
        except Exception as e:  # noqa: BLE001
            self._fail(f"加载任务失败: {e}")
            return None
        if not resolved:
            self._fail("没有启用的任务")
            return None
        return self._enqueue(_Job(kind="once", tasks=resolved, source=source))

    def start_resident(self, *, source: str = "resident") -> bool:
        """常驻模式：按各任务的 interval 轮转（旧 Scheduler 的语义）。"""
        try:
            tasks = list(self._tasks_provider(self._app_config()))
        except Exception as e:  # noqa: BLE001
            self._fail(f"加载任务失败: {e}")
            return False
        if not tasks:
            self._fail("没有启用的任务")
            return False
        with self._cond:
            if self._shutdown:
                self._last_error = "协调器已关闭"
                return False
            if self._active is not None or self._pending or self._stop_in_progress:
                who = self._current_task or "其它任务"
                self._last_error = f"忙：正在运行 {who}（等它结束再开常驻）"
                self._bump_locked()
                return False
            if self._resident:
                return True
            self._resident = True
            self._resident_tasks = tasks
            self._resident_source = source or "resident"
            self._resident_err_at = 0.0
            self._last_error = ""
            self._bump_locked()
            self._cond.notify_all()
            self._ensure_thread_locked()
            return True

    def stop(self, timeout: float = 15.0) -> bool:
        """停止：取消当前任务 + 清队列 + 停常驻 + 释放运行环境（App）。幂等。"""
        with self._cond:
            self._resident = False
            self._resident_tasks = []
            self._pending.clear()
            if self._active is not None:
                self._stop_in_progress = True
                ev = self._active_cancel
                if ev is not None:
                    try:
                        ev.reason = "cancelled"
                    except Exception:  # noqa: BLE001
                        pass
                    ev.set()
            self._pause_event.clear()
            self._cond.notify_all()
            deadline = time.time() + max(0.1, float(timeout))
            while (self._active is not None or self._pending) and time.time() < deadline:
                self._cond.wait(0.05)
            idle = self._active is None and not self._pending
            if idle:
                self._stop_in_progress = False
            self._bump_locked()
        if idle:
            self._release_app()
        return idle

    def pause(self) -> bool:
        """暂停：当前任务在下一个 sleep / wait 处停住；常驻模式不再起新任务；暂停不计超时。"""
        with self._cond:
            if not self._pause_event.is_set():
                self._pause_event.set()
                self._bump_locked()
                self._cond.notify_all()
            return True

    def resume(self) -> bool:
        with self._cond:
            if self._pause_event.is_set():
                self._pause_event.clear()
                self._bump_locked()
                self._cond.notify_all()
            return True

    def toggle_pause(self) -> bool:
        return self.resume() if self.is_paused else self.pause()

    def cancel_active(self, reason: str = "cancelled") -> bool:
        """取消当前活动任务（不动常驻模式 / 不释放运行环境）。没有活动任务返回 False。"""
        with self._cond:
            if self._active is None:
                return False
            ev = self._active_cancel
            if ev is not None:
                try:
                    ev.reason = str(reason or "cancelled")
                except Exception:  # noqa: BLE001
                    pass
                ev.set()
            return True

    def shutdown(self, timeout: float = 15.0) -> None:
        """退出进程用：stop + 结束 worker 线程。"""
        try:
            self.stop(timeout=timeout)
        except Exception:  # noqa: BLE001
            pass
        with self._cond:
            self._shutdown = True
            self._cond.notify_all()
            th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        with self._cond:
            self._thread = None

    # ── App 运行环境（窗口消失 / 出现时重建）───────────────────────────────
    def _release_app(self) -> None:
        with self._cond:
            app = self._app
            self._app = None
        if app is None:
            return
        try:
            if hasattr(app, "stop_resources"):
                app.stop_resources()
            elif hasattr(app, "stop"):
                app.stop()
        except Exception:  # noqa: BLE001
            log.debug("释放 App 失败", exc_info=True)

    def _hotkey_handlers(self, app: Any) -> dict[str, Callable[[], Any]]:
        return {
            "start": self.resume,
            "stop": self.stop,
            "pause": self.toggle_pause,
            "screenshot": (lambda: app.snapshot("hotkey"))
            if hasattr(app, "snapshot") else (lambda: None),
            "continue_route": _route_continue,
        }

    def _ensure_app(self) -> Any:
        """确保有一个可用的 App 运行环境。

        窗口换了（hwnd 变了）→ 交给 App.ensure_window_binding() 就地重绑 capture/input；
        窗口消失 → 释放旧 App、等窗口出现后重建（现有逻辑不变）。
        """
        with self._cond:
            app = self._app
        if app is not None and getattr(app, "resources_started", False):
            # 窗口变化跟随：App 自己找目标窗口，hwnd 不同就重绑（不重建 App、不重复造逻辑）
            ensure = getattr(app, "ensure_window_binding", None)
            if callable(ensure):
                try:
                    if ensure():
                        self._emit(SchedulerEvent(
                            "window", "",
                            "游戏窗口已切换，运行环境已重绑到新窗口（capture / input 已重建）",
                            source="coordinator"))
                        return app
                except Exception:  # noqa: BLE001
                    log.debug("窗口重绑检查失败", exc_info=True)
            try:
                alive = bool(app.window_alive()) if hasattr(app, "window_alive") else True
            except Exception:  # noqa: BLE001
                alive = False
            if alive:
                return app
            self._emit(SchedulerEvent("window", "",
                                      "游戏窗口已消失，释放运行环境（等窗口出现后重建 App）",
                                      source="coordinator"))
            self._release_app()
            app = None
        if app is None:
            app = self._app_factory()
            with self._cond:
                self._app = app
        if not getattr(app, "resources_started", False):
            handlers = self._hotkey_handlers(app)
            try:
                if hasattr(app, "start_resources"):
                    app.start_resources(hotkey_handlers=handlers)
                elif hasattr(app, "start"):
                    app.start()
                else:
                    raise RuntimeError("App 没有 start_resources() / start()")
            except Exception:
                try:
                    if hasattr(app, "stop_resources"):
                        app.stop_resources()
                except Exception:  # noqa: BLE001
                    pass
                raise
        return app

    # ── 执行 ────────────────────────────────────────────────────────────
    @staticmethod
    def _task_needs_app(task: Task) -> bool:
        """任务是否需要 App 运行环境（抓图/输入/窗口）。

        任务类可用属性 ``needs_window = False`` 声明自己不需要窗口（open_game 就是）；
        没有该属性的旧任务 / 插件按名字兜底（``open_game`` 也不需要）。
        """
        flag = getattr(task, "needs_window", None)
        if flag is not None:
            return bool(flag)
        return getattr(task, "name", "") not in _WINDOWLESS_TASK_NAMES

    def _windowless_context(self, run_id: str) -> Any:
        """给不需要窗口的任务（open_game）造一个轻量 TaskContext：只有 log/sleep/should_stop。

        不依赖 App / 抓图 / 输入；execute_task 仍会正常绑定取消 / 暂停 / 超时 / run_id。
        """
        from ..config import AppConfig, TEMPLATE_DIR
        from ..logger import TaskLogger
        from .base import TaskContext

        try:
            config = AppConfig.load()
        except Exception:  # noqa: BLE001
            config = None
        return TaskContext(
            capture=None,
            input_=None,
            config=config,
            logger=TaskLogger("scheduler"),
            template_dir=TEMPLATE_DIR,
            frame_source=None,
            run_id=run_id,
        )

    # ── 游戏就绪等待（标题/加载/unknown 不算就绪）────────────────────────
    def _probe_game_state(self, ctx: Any) -> tuple[str, Any]:
        """抓新帧并识别 screen_state；识别失败/抓不到帧 → ("unknown", frame)。"""
        frame = None
        try:
            ctx.invalidate()
            frame = ctx.frame(force=True)
        except Exception:  # noqa: BLE001
            try:
                frame = ctx.grab_or_none()
            except Exception:  # noqa: BLE001
                frame = None
        if self.game_ready_detector is not None:
            try:
                res = self.game_ready_detector(frame)
                if isinstance(res, (tuple, list)):
                    state = str(res[0] if res else "")
                else:
                    state = str(res or "")
                return (state or "unknown"), frame
            except Exception:  # noqa: BLE001
                return "unknown", frame
        if frame is None:
            return "unknown", frame
        try:
            from ..vision.screen_state import detect_state
            state = detect_state(frame)[0]
            return (str(state) if state else "unknown"), frame
        except Exception:  # noqa: BLE001
            return "unknown", frame

    def _try_click_start_journey(self, ctx: Any, frame: Any) -> bool:
        """标题画面：只按 OCR 命中的「开始旅程」文字框中心点击（不写死坐标）。"""
        if not self.game_ready_click_title:
            return False
        items: list[Any] = []
        try:
            ocr = getattr(ctx, "ocr", None)
            if frame is not None and ocr is not None and getattr(ocr, "available", True):
                items = list(ocr.read(frame, None, min_conf=0.5) or [])
        except Exception:  # noqa: BLE001
            items = []
        if not items:
            try:
                items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.5) or [])
            except Exception:  # noqa: BLE001
                items = []
        for it in items:
            text = str(getattr(it, "text", "") or "")
            if not any(k in text for k in _START_JOURNEY_TEXTS):
                continue
            box = getattr(it, "box", None)
            center = getattr(it, "center", None)
            try:
                if center is not None:
                    cx, cy = int(center[0]), int(center[1])
                elif box is not None and len(box) >= 4:
                    cx, cy = int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
                else:
                    continue
            except (TypeError, ValueError, IndexError):
                continue
            try:
                ctx.click(cx, cy)
                ctx.log.action("[等待] 标题画面：OCR 找到「开始旅程」(%d,%d)，点一下", cx, cy)
            except Exception:  # noqa: BLE001
                return False
            try:
                ctx.invalidate()
            except Exception:  # noqa: BLE001
                pass
            return True
        return False

    def _try_confirm_resource_update(self, ctx: Any, frame: Any) -> bool:
        """游戏资源更新提示框（需要更新xxx的游戏资源 / 退出 / 确定）：点「确定」让它更新。"""
        ocr = getattr(ctx, "ocr", None)
        items: list[Any] = []
        try:
            if frame is not None and ocr is not None and getattr(ocr, "available", True):
                items = list(ocr.read(frame, None, min_conf=0.5) or [])
        except Exception:  # noqa: BLE001
            items = []
        upd_keys = ("需要更新", "游戏资源", "资源更新", "更新资源", "下载资源")
        upd_box = None
        for it in items:
            if any(k in str(getattr(it, "text", "") or "") for k in upd_keys):
                upd_box = getattr(it, "box", None)
                break
        if upd_box is None:
            return False
        if time.time() - float(getattr(self, "_last_update_click", 0.0) or 0.0) < 15.0:
            return False

        def _center(it: Any) -> tuple[int, int] | None:
            center = getattr(it, "center", None)
            box = getattr(it, "box", None)
            try:
                if center is not None:
                    return int(center[0]), int(center[1])
                if box is not None and len(box) >= 4:
                    return int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
            except (TypeError, ValueError, IndexError):
                pass
            return None

        cx = cy = None
        for it in items:
            text = str(getattr(it, "text", "") or "")
            if any(k in text for k in ("确定", "確認", "确认")):
                c = _center(it)
                if c is not None:
                    cx, cy = c
                    break
        if cx is None:
            # 全屏 OCR 读不出「确定」按钮（✓ 图标挡着）→ 把弹窗区域放大再读一次
            img = getattr(frame, "image", None)
            try:
                import cv2
                from ...capture.frame import Frame
                h, w = int(img.shape[0]), int(img.shape[1])
                x0 = max(0, int(upd_box[0]) - 350)
                x1 = min(w, int(upd_box[0]) + int(upd_box[2]) + 350)
                y0 = max(0, int(upd_box[1]) - 130)
                y1 = min(h, int(upd_box[1]) + 200)
                big = cv2.resize(img[y0:y1, x0:x1], None, fx=2.0, fy=2.0,
                                 interpolation=cv2.INTER_CUBIC)
                for it in ocr.read(Frame(image=big), None, min_conf=0.4) or []:
                    text = str(getattr(it, "text", "") or "")
                    box = getattr(it, "box", None)
                    if "定" not in text or box is None or len(box) < 4:
                        continue
                    cx = int(x0 + (box[0] + box[2] / 2) / 2.0)
                    cy = int(y0 + (box[1] + box[3] / 2) / 2.0)
                    break
            except Exception:  # noqa: BLE001
                cx = None
        if cx is None:
            return False
        try:
            ctx.click(cx, cy)
            self._last_update_click = time.time()
            msg = f"[更新] 标题画面提示需要更新游戏资源 → 点「确定」({cx},{cy})，等更新完成"
            try:
                ctx.log.action(msg)
            except Exception:  # noqa: BLE001
                pass
            log.info(msg)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _wait_game_ready(self, ctx: Any, cancel_event: Any, task_name: str) -> tuple[bool, str]:
        """轮询等游戏进入就绪画面；返回 (ready, last_state)。

        - title / loading / unknown → 等待（每 game_ready_poll 秒抓新帧重试），最多 game_ready_timeout 秒；
        - title 且 OCR 读到「开始旅程」→ 顺手点一下再继续等；
        - 日志：[等待] 游戏还在 title，2 秒后重试 / [就绪] 游戏已进入 main_hud，开始 <task>。
        """
        timeout = self.game_ready_timeout
        poll = self.game_ready_poll
        start = time.time()
        deadline = start + timeout
        state = "unknown"
        last_log_at = 0.0
        last_logged_state = ""
        attempt = 0
        while True:
            if cancel_event.is_set() or self._shutdown:
                return False, state
            attempt += 1
            state, frame = self._probe_game_state(ctx)
            if state not in _GAME_UNREADY_STATES:
                msg = f"[就绪] 游戏已进入 {state}，开始 {task_name}"
                try:
                    ctx.log.info(msg)
                except Exception:  # noqa: BLE001
                    pass
                log.info(msg)
                return True, state
            if state == "title":
                try:
                    self._try_click_start_journey(ctx, frame)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if self._try_confirm_resource_update(ctx, frame):
                    deadline = max(deadline, time.time() + 1800.0)
                    start = time.time()
            except Exception:  # noqa: BLE001
                pass
            now = time.time()
            remaining = deadline - now
            if remaining <= 0:
                msg = (f"[等待] 等不到游戏进入就绪（状态：{state}，已等 {now - start:.0f}s）")
                try:
                    ctx.log.warn(msg)
                except Exception:  # noqa: BLE001
                    pass
                log.warning(msg)
                return False, state
            if attempt == 1 or state != last_logged_state or (now - last_log_at) >= max(1.0, poll):
                wait_s = min(poll, remaining)
                msg = (f"[等待] 游戏还在 {state}，{wait_s:.0f} 秒后重试"
                       f"（已等 {now - start:.0f}s，任务 {task_name} 还没开始）")
                try:
                    ctx.log.info(msg)
                except Exception:  # noqa: BLE001
                    pass
                log.info(msg)
                last_log_at = now
                last_logged_state = state
            cancel_event.wait(min(poll, remaining))

    def _session_for(self, app: Any) -> Any:
        if self._session_cache is not None:
            return self._session_cache
        if self._session_override is not None:
            self._session_cache = self._session_override
            return self._session_cache
        sess = getattr(app, "session", None) if app is not None else None
        if sess is None:
            try:
                from ..session import SessionStore

                sess = SessionStore()
            except Exception:  # noqa: BLE001
                sess = None
        self._session_cache = sess
        return sess

    def _record_session(self, app: Any, task: Task, result: TaskResult, run_id: str,
                        started_at: float, ended_at: float, source: str) -> None:
        session = self._session_for(app)
        if session is None:
            return
        seconds = max(0.0, float(ended_at) - float(started_at))
        try:
            session.record(
                task.name, result.verb.value, result.message, seconds=seconds,
                stats=dict(result.stats or {}), run_id=result.run_id or run_id,
                started_at=started_at, ended_at=ended_at,
                reason=result.reason or "", source=source or "",
            )
        except TypeError:
            # 兼容旧签名的 SessionStore（测试注入的假 store）
            try:
                session.record(task.name, result.verb.value, result.message,
                               seconds=seconds, stats=dict(result.stats or {}))
            except Exception:  # noqa: BLE001
                log.debug("会话记录写入失败", exc_info=True)
        except Exception:  # noqa: BLE001
            log.debug("会话记录写入失败", exc_info=True)

    def _worker_loop(self) -> None:
        while True:
            job: Optional[_Job] = None
            with self._cond:
                while True:
                    if self._shutdown:
                        return
                    if self._pending:
                        job = self._pending.popleft()
                        break
                    if self._resident and not self._pause_event.is_set():
                        task = self._next_due_resident_locked()
                        if task is not None:
                            job = _Job(kind="resident", tasks=[task],
                                       source=self._resident_source)
                            break
                        wait = self._resident_wait_locked()
                        self._cond.wait(min(max(0.05, wait), 1.0))
                        continue
                    if not self._resident:
                        self._cond.wait(0.2)
                        continue
                    # 常驻 + 暂停：等 resume / stop
                    self._cond.wait(0.1)
                self._active = job
                if job.kind in ("pipeline", "once"):
                    self._progress = {
                        "index": 0, "total": len(job.tasks),
                        "names": [t.name for t in job.tasks], "done": [],
                    }
                self._bump_locked()
            try:
                self._run_job(job)
            except Exception:  # noqa: BLE001  兜底：worker 不能死
                log.exception("协调器执行异常")
                with self._cond:
                    self._last_error = "协调器内部异常（详见日志）"
                self._emit(SchedulerEvent("error", "", "协调器内部异常（详见日志）",
                                          source=job.source))
            finally:
                with self._cond:
                    release_app = bool(self._release_after_job)
                    self._release_after_job = False
                if release_app:
                    # after_action=stop：job 结束后再释放运行环境（不能在 job 里等自己）；
                    # 先释放再把 active 清掉，保证 wait_idle() 返回时 App 已经释放。
                    self._release_app()
                with self._cond:
                    self._active = None
                    self._active_cancel = None
                    self._stop_in_progress = False
                    self._current_task = ""
                    self._current_run_id = ""
                    self._current_source = ""
                    self._current_started_at = 0.0
                    self._current_started_mono = 0.0
                    if self._progress:
                        self._last_progress = dict(self._progress)
                    self._progress = {}
                    self._bump_locked()
                    self._cond.notify_all()

    def _next_due_resident_locked(self) -> Optional[Task]:
        due = [t for t in self._resident_tasks if bool(getattr(t, "due", False))]
        if not due:
            return None
        due.sort(key=lambda t: getattr(t, "next_run", 0.0))
        return due[0]

    def _resident_wait_locked(self) -> float:
        upcoming = [getattr(t, "next_run", 0.0) for t in self._resident_tasks
                    if getattr(t, "enabled", True)]
        if not upcoming:
            return 1.0
        return max(0.05, min(60.0, min(upcoming) - time.time()))

    def _run_job(self, job: _Job) -> None:
        source = job.source
        job_cancel = threading.Event()
        with self._cond:
            self._active_cancel = job_cancel
            if job.kind in ("pipeline", "once"):
                self._progress = {
                    "index": 0, "total": len(job.tasks),
                    "names": [t.name for t in job.tasks], "done": [],
                }
        # App 运行环境延迟到「第一个需要窗口的任务」再建：
        # 一条龙第一步是 open_game（拉起游戏/等窗口），它本来就不需要 App。
        app = None
        recovery_watcher = None

        def _app_unavailable(err: Exception, task_name: str) -> None:
            msg = str(err) or type(err).__name__
            with self._cond:
                self._last_error = f"运行环境启动失败: {msg}"
                self._bump_locked()
            emit_err = True
            if job.kind == "resident":
                now = time.time()
                with self._cond:
                    emit_err = (now - self._resident_err_at) >= 10.0
                    if emit_err:
                        self._resident_err_at = now
            if emit_err:
                self._emit(SchedulerEvent(
                    "error", task_name, f"运行环境不可用: {msg}", source=source))

        results: list[tuple[Task, TaskResult]] = []
        attempts: dict[str, int] = {}
        stopped_early = False
        job_started = time.time()
        total = len(job.tasks)
        for idx, task in enumerate(job.tasks):
            if job_cancel.is_set() or self._shutdown:
                break
            # 暂停时不在任务之间往前推进（已有任务的 ctx.sleep 自己会停）
            while self._pause_event.is_set() and not job_cancel.is_set() and not self._shutdown:
                time.sleep(0.05)
            if job_cancel.is_set() or self._shutdown:
                break
            run_id = job.job_id if (job.kind == "run" and total == 1) else new_run_id()
            started_at = time.time()
            with self._cond:
                self._current_task = task.name
                self._current_run_id = run_id
                self._current_source = source
                self._current_started_at = started_at
                self._current_started_mono = time.monotonic()
                self._bump_locked()
            needs_app = self._task_needs_app(task)
            if needs_app and app is None:
                try:
                    app = self._ensure_app()
                except Exception as e:  # noqa: BLE001
                    if idx == 0:
                        # 和旧行为一致：第一个任务就需要 App 但窗口不在 → 报错退出本 job
                        if job.kind == "resident" and job.tasks:
                            job.tasks[0].next_run = time.time() + self.resident_retry_delay
                        _app_unavailable(e, task.name)
                        return
                    # 前面不需要窗口的任务（如 open_game）已经跑完，但后面需要窗口时仍没有窗口：
                    # 记错误、保留已完成结果，中止本 job（pipeline 仍会发 pipeline_finish 汇总）
                    if job.kind == "resident":
                        task.next_run = time.time() + self.resident_retry_delay
                    _app_unavailable(e, task.name)
                    break
            if job.kind == "pipeline" and recovery_watcher is None:
                recovery_watcher = self._make_recovery_watcher()
                if recovery_watcher is not None:
                    recovery_watcher.start()
            try:
                if needs_app:
                    ctx = app.new_context(run_id=run_id)
                else:
                    ctx = self._windowless_context(run_id)
            except Exception as e:  # noqa: BLE001
                with self._cond:
                    self._last_error = f"创建任务上下文失败: {e}"
                    self._bump_locked()
                self._emit(SchedulerEvent("error", task.name,
                                          f"创建任务上下文失败: {e}", source=source))
                if job.kind == "resident":
                    task.next_run = time.time() + self.resident_retry_delay
                continue
            try:
                if getattr(self, "on_recognition", None) is not None:
                    ctx.on_recognition = self.on_recognition
            except Exception:  # noqa: BLE001
                pass
            not_ready = False
            if needs_app and task.name not in _READY_GATE_EXEMPT:
                ready, ready_state = self._wait_game_ready(ctx, job_cancel, task.name)
                if not ready:
                    if job_cancel.is_set() or self._shutdown:
                        break
                    not_ready = True
            if not_ready:
                # 等不到游戏进入就绪：不执行本任务，产出 defer（保留前面 open_game 的结果）
                msg = f"等不到游戏进入就绪（状态：{ready_state}）"
                with self._cond:
                    self._last_error = msg
                    self._bump_locked()
                result = TaskResult.defer(self.game_ready_defer_seconds, msg,
                                          reason="not_ready")
                result.run_id = run_id
                self._emit(SchedulerEvent(
                    "start", task.name, f"开始 {task.label}（等待游戏就绪）",
                    run_id=run_id, source=source, started_at=started_at))
                self._emit(SchedulerEvent(
                    "finish", task.name, f"defer {msg}", result,
                    run_id=run_id, source=source, started_at=started_at,
                    ended_at=time.time()))
            else:
                result = execute_task(
                    task, ctx, run_id=run_id, source=source,
                    cancel_event=job_cancel, pause_event=self._pause_event,
                    on_event=self._emit,
                    # 无窗口任务（open_game）不跑 back_to_main 之类的界面准备
                    prepare=(lambda c=ctx: self._prepare(c)) if needs_app else None,
                )
            ended_at = time.time()
            if job.kind == "resident":
                try:
                    task.schedule(result)
                except Exception:  # noqa: BLE001
                    log.debug("任务排期失败", exc_info=True)
            with self._cond:
                self._last_result = result
                self._last_task = task.name
                self._last_run_id = result.run_id or run_id
                self._last_reason = result.reason or ""
                self._last_source = source
                self._last_finished_at = ended_at
                if job.kind in ("pipeline", "once"):
                    done = list(self._progress.get("done", []))
                    done.append({
                        "task": task.name, "verb": result.verb.value,
                        "message": result.message, "reason": result.reason or "",
                        "run_id": result.run_id or run_id,
                        "carry": dict(result.carry or {}),
                    })
                    self._progress = {
                        "index": idx + 1, "total": total,
                        "names": [t.name for t in job.tasks], "done": done,
                    }
                self._bump_locked()
            self._record_session(app, task, result, run_id, started_at, ended_at, source)
            results.append((task, result))
            if not_ready:
                # 游戏没就绪导致本任务 defer：后面的任务不再空等，直接结束本 job
                break
            if job.kind in ("pipeline", "once") and job_cancel.is_set():
                break
            if job.kind in ("pipeline", "once") and result.verb is not Verb.DONE:
                from ..failure_policy import decide_failure, policy_for_task
                pol = policy_for_task(task.name, getattr(self, "config_dir", None))
                n = attempts.get(task.name, 0) + 1
                attempts[task.name] = n
                decision = decide_failure(pol, n, stop_on_failure=job.stop_on_failure)
                if decision == "retry":
                    log.info("失败策略：任务 %s 第 %d 次失败（%s）→ 重试（%d/%d，间隔 %.1fs）",
                             task.name, n, result.reason or result.message or result.verb.value,
                             n, pol.retries, pol.retry_delay)
                    self._emit(SchedulerEvent(
                        "retry", task.name,
                        f"任务失败，重试第 {n}/{pol.retries} 次", source=source,
                        stats={"attempt": n, "max_retries": pol.retries}))
                    if results and results[-1][0] is task:
                        results.pop()
                    with self._cond:
                        if job.kind in ("pipeline", "once") and self._progress.get("done"):
                            self._progress["done"].pop()
                        self._bump_locked()
                    if pol.retry_delay > 0:
                        job_cancel.wait(min(float(pol.retry_delay), 300.0))
                    if job_cancel.is_set() or self._shutdown:
                        break
                    # 下一轮 for 会按 idx+1 取到插入的重试项
                    job.tasks.insert(idx + 1, task)
                    continue
                if decision == "skip":
                    log.warning("失败策略：任务 %s → 跳过（%s）", task.name,
                                result.reason or result.message or result.verb.value)
                    self._emit(SchedulerEvent("skip", task.name, "失败策略 skip：继续后续任务",
                                              source=source))
                    continue
                if job.stop_on_failure or decision == "stop":
                    stopped_early = True
                    break

        if recovery_watcher is not None:
            try:
                recovery_watcher.stop(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
        if job.kind in ("pipeline", "once"):
            summary = "；".join(f"{t.name}:{r.verb.value}" for t, r in results) or "（未执行）"
            from ..failure_policy import aggregate_failures, failure_entries
            failures = failure_entries(results)
            agg = aggregate_failures(results, log_dir=getattr(self, "log_dir", None))
            if agg:
                summary = f"{summary}｜{agg}"
                log.warning("一条龙%s", agg)
            self._emit(SchedulerEvent(
                "pipeline_finish", "", summary,
                stats={"results": [{"task": t.name, "verb": r.verb.value,
                                    "reason": r.reason or "", "run_id": r.run_id}
                                   for t, r in results],
                       "stop_on_failure": bool(job.stop_on_failure),
                       "stopped_early": bool(stopped_early),
                       "after_action": job.after_action,
                       "completed": len(results),
                       "total": total,
                       "failures": failures},
                source=source, started_at=job_started, ended_at=time.time()))
            self._apply_after_action(job.after_action)

    # ── 掉线 / 卡死恢复（bso_gi.recovery.RecoveryWatcher）──────────────────
    def _make_recovery_watcher(self):
        """给一条龙建一个恢复看门狗（窗口消失重新拉起 / 画面长时间不动按一次 ESC）。"""
        try:
            from ..recovery import RecoveryWatcher, load_recovery_policy
            pol = self._recovery_policy or load_recovery_policy(getattr(self, 'config_dir', None))
            if not pol.enabled:
                return None

            def _app():
                with self._cond:
                    return self._app

            def _window_alive():
                app = _app()
                if app is None:
                    return True
                return bool(app.window_alive()) if hasattr(app, 'window_alive') else True

            def _relaunch():
                return self._recovery_relaunch_open_game()

            def _frame():
                app = _app()
                if app is None:
                    return None
                ctx = getattr(self, '_recovery_ctx', None)
                if ctx is None or getattr(ctx, '_recovery_app', None) is not app:
                    ctx = app.new_context(run_id='recovery')
                    try:
                        ctx._recovery_app = app
                    except Exception:  # noqa: BLE001
                        pass
                    self._recovery_ctx = ctx
                fr = ctx.grab_or_none() if hasattr(ctx, 'grab_or_none') else ctx.grab()
                return getattr(fr, 'image', fr)

            def _waiting():
                snap = self.snapshot()
                return snap.get('state') == 'running' and bool(snap.get('current_task'))

            def _nudge():
                app = _app()
                if app is None:
                    return False
                ctx = getattr(self, '_recovery_ctx', None)
                if ctx is None:
                    ctx = app.new_context(run_id='recovery')
                    try:
                        ctx._recovery_app = app
                    except Exception:  # noqa: BLE001
                        pass
                    self._recovery_ctx = ctx
                from ..actions import press
                press(ctx, 'escape')
                return True

            return RecoveryWatcher(window_alive=_window_alive, relaunch=_relaunch,
                                   frame_getter=_frame, is_waiting=_waiting, nudge=_nudge,
                                   policy=pol, on_event=self._on_recovery_event)
        except Exception:  # noqa: BLE001
            log.debug("恢复看门狗创建失败", exc_info=True)
            return None

    def _on_recovery_event(self, ev: dict) -> None:
        action = str((ev or {}).get('action') or '')
        msg = str((ev or {}).get('message') or '')
        if not msg:
            return
        kind = 'nudge' if action == 'stall_nudge' else 'recovery'
        try:
            task = self.current_task or ''
        except Exception:  # noqa: BLE001
            task = ''
        self._emit(SchedulerEvent(kind, task, msg, source="recovery"))

    def _recovery_relaunch_open_game(self) -> bool:
        """窗口消失后的恢复动作：释放旧 App → 走 open_game 重新拉起（等就绪）。"""
        try:
            self._release_app()
        except Exception:  # noqa: BLE001
            pass
        self._recovery_ctx = None
        self._emit(SchedulerEvent("recovery", "", "游戏窗口消失 → 走 open_game 重新拉起",
                                  source="recovery"))
        factory = getattr(self, '_task_factory', None)
        if not callable(factory):
            try:
                self._ensure_app()
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("恢复：重建运行环境失败：%s", e)
                return False
        try:
            task = factory('open_game')
            rid = new_run_id()
            ctx = self._windowless_context(rid)
            res = execute_task(task, ctx, run_id=rid, source="recovery",
                               cancel_event=threading.Event(), pause_event=self._pause_event,
                               on_event=self._emit)
            log.info("恢复：open_game 重新拉起结果 %s %s", getattr(res.verb, 'value', res.verb), res.message)
            return res.verb is Verb.DONE
        except Exception as e:  # noqa: BLE001
            log.warning("恢复：open_game 重新拉起异常：%s", e)
            return False

    def _apply_after_action(self, action: str) -> None:
        """一条龙结束后的动作（对应 onedragon v2 的 after_action）。

        - ``""``：什么都不做；
        - ``"stop"``：停掉常驻、清空队列，并在本 job 收尾后释放运行环境（App）；
        - ``"wait"``：等当前任务结束——本 job 在这里已经结束（收尾即 idle），
          所以只发一个事件、不额外停常驻。
        """
        action = str(action or "").strip().lower()
        if action == "stop":
            with self._cond:
                self._resident = False
                self._resident_tasks = []
                self._pending.clear()
                self._pause_event.clear()
                self._release_after_job = True
                self._bump_locked()
            self._emit(SchedulerEvent(
                "after_action", "", "stop：停止常驻 / 清空队列 / 释放运行环境",
                source="pipeline"))
        elif action == "wait":
            self._emit(SchedulerEvent(
                "after_action", "", "wait：等当前任务结束（当前任务结束即 idle）",
                source="pipeline"))


# ── 进程级单例 ───────────────────────────────────────────────────────────────
_COORDINATOR: Optional[TaskCoordinator] = None
_COORDINATOR_LOCK = threading.Lock()


def get_coordinator(**kwargs: Any) -> TaskCoordinator:
    """取进程级唯一协调器（第一次调用时用 kwargs 创建）。"""
    global _COORDINATOR
    with _COORDINATOR_LOCK:
        if _COORDINATOR is None:
            _COORDINATOR = TaskCoordinator(**kwargs)
        return _COORDINATOR


def set_coordinator(coordinator: Optional[TaskCoordinator]) -> Optional[TaskCoordinator]:
    """替换全局实例（测试 / 嵌入用）；返回旧实例。传入 None 等于清空。"""
    global _COORDINATOR
    with _COORDINATOR_LOCK:
        old = _COORDINATOR
        _COORDINATOR = coordinator
        return old


def reset_coordinator(shutdown: bool = True) -> None:
    """丢掉全局实例（测试用）；默认把旧实例 shutdown 掉。"""
    old = set_coordinator(None)
    if old is not None and shutdown:
        try:
            old.shutdown()
        except Exception:  # noqa: BLE001
            pass
