"""应用装配：把抓图、输入、任务、调度器接起来。

GUI 和 CLI 都只跟 App 打交道。

App 现在分两层：
- :meth:`App.start_resources` / :meth:`App.stop_resources`：只建「运行环境」
  （窗口 → 抓图 → 帧缓冲 → 输入 → 热键），供 :class:`~bso_gi.tasks.coordinator.TaskCoordinator`
  复用；窗口消失 / 出现时协调器会丢掉旧 App、重建一个新的。
- :meth:`App.start`：旧入口（CLI / 脚本用）——建运行环境 + 建任务 + 建调度器。
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Optional

from .capture import ScreenCapture
from .config import AppConfig, ROOT, TEMPLATE_DIR, ensure_dirs
from .input import InputController
from .logger import TaskLogger
from .session import SessionStore
from .tasks.base import TaskContext
from .tasks.scheduler import Scheduler, SchedulerEvent
from .win32 import api
from .win32.window import AZUR_PROMILIA, WindowInfo, find_game_window

log = logging.getLogger(__name__)


class AppError(RuntimeError):
    pass


def record_event_to_session(session: Any, ev: Optional[SchedulerEvent]):
    """把一次任务执行产出统一写进 session：name / run_id / start / end / verb / message / stats。

    调度器（App._on_event）和协调器都用这一个格式。返回 SessionRecord 或 None。
    """
    if session is None or ev is None:
        return None
    if ev.kind != "finish":
        return None
    result = ev.result
    try:
        secs = float((ev.stats or {}).get("_seconds", 0.0))
    except Exception:  # noqa: BLE001
        secs = 0.0
    if not secs and ev.started_at and ev.ended_at:
        secs = max(0.0, float(ev.ended_at) - float(ev.started_at))
    stats = {k: v for k, v in (ev.stats or {}).items() if not str(k).startswith("_")}
    verb = result.verb.value if result is not None else ev.kind
    message = result.message if result is not None else ev.message
    reason = result.reason if result is not None else ""
    try:
        return session.record(
            ev.task, verb, message, seconds=secs, stats=stats,
            run_id=ev.run_id, started_at=ev.started_at, ended_at=ev.ended_at,
            reason=reason, source=ev.source,
        )
    except TypeError:
        # 兼容只有旧签名的 SessionStore（测试里注入的假 store）
        try:
            return session.record(ev.task, verb, message, seconds=secs, stats=stats)
        except Exception:  # noqa: BLE001
            log.debug("会话记录写入失败", exc_info=True)
            return None
    except Exception:  # noqa: BLE001
        log.debug("会话记录写入失败", exc_info=True)
        return None


class App:
    """一次运行 = 一个 App 实例。"""

    def __init__(
        self,
        capture_backend: str = "auto",
        input_backend: str | None = None,
        only_tasks: Optional[list[str]] = None,
        dry_run: bool = False,
        on_event: Optional[Callable[[SchedulerEvent], None]] = None,
    ):
        self.config = AppConfig.load()
        self.capture_backend = capture_backend or self.config.capture.backend
        self.input_backend = input_backend or self.config.input.backend
        self.only_tasks = only_tasks
        self.dry_run = dry_run
        self.on_event = on_event

        self.window: Optional[WindowInfo] = None
        self.capture: Optional[ScreenCapture] = None
        self.input: Optional[InputController] = None
        self.scheduler: Optional[Scheduler] = None
        self.frames = None
        self.hotkeys = None
        self.session = SessionStore()
        self._started = False
        self._resources_started = False
        self._resources_lock = threading.RLock()

    # ── 生命周期：运行环境（协调器复用）─────────────────────────────────
    @property
    def resources_started(self) -> bool:
        return bool(self._resources_started)

    def start_resources(self, hotkey_handlers: Optional[dict] = None) -> "App":
        """只启动运行环境（窗口 / 抓图 / 帧缓冲 / 输入，可选热键）。

        可重复调用（已启动则直接返回）。失败会清理已建的部分再抛出异常，
        方便协调器在窗口出现后重试。
        """
        with self._resources_lock:
            if self._resources_started:
                return self
            ensure_dirs()
            api.set_process_dpi_aware()
            try:
                self.config = AppConfig.load()
                self.window = self.locate()
                log.info("锁定窗口: %s", self.window.describe())

                self.capture = ScreenCapture(self.window.hwnd, backend=self.capture_backend)
                self.capture.start()
                log.info("抓图后端: %s",
                         self.capture.backend.name if self.capture.backend else "?")

                # 后台持续抓帧：任务里高频取帧时不重复调后端
                from .capture.buffer import FrameBuffer

                self.frames = FrameBuffer(self.capture, max_age=0.12, background=True,
                                          interval=0.04).start()

                self.input = InputController(
                    self.window.hwnd,
                    backend=self.input_backend,
                    focus_on_demand=self.config.input.focus_on_demand,
                    key_mode=getattr(self.config.input, "key_mode", "vk"),
                )
                self.input.start()
                self._resources_started = True
            except Exception:
                self._release_resources()
                raise
        if hotkey_handlers:
            self._setup_hotkeys(hotkey_handlers)
        return self

    def _release_resources(self) -> None:
        """释放运行环境（不抛异常）。"""
        if getattr(self, "hotkeys", None) is not None:
            try:
                self.hotkeys.stop()
            except Exception:  # noqa: BLE001
                pass
            self.hotkeys = None
        if getattr(self, "frames", None) is not None:
            try:
                self.frames.stop()
            except Exception:  # noqa: BLE001
                pass
            self.frames = None
        if getattr(self, "input", None) is not None:
            try:
                self.input.close()
            except Exception:  # noqa: BLE001
                pass
            self.input = None
        if getattr(self, "capture", None) is not None:
            try:
                self.capture.stop()
            except Exception:  # noqa: BLE001
                pass
            self.capture = None
        self.window = None
        self._resources_started = False

    def stop_resources(self) -> None:
        """停掉运行环境（热键 / 帧缓冲 / 输入 / 抓图）。调度器不在这里管。"""
        with self._resources_lock:
            self._release_resources()

    def window_alive(self) -> bool:
        """运行环境用的窗口还在不在（协调器据此判断要不要重建 App）。"""
        w = self.window
        if w is None:
            return False
        try:
            return bool(api.user32.IsWindow(int(w.hwnd)))
        except Exception:  # noqa: BLE001
            return False

    def new_context(self, run_id: str = "") -> TaskContext:
        """给协调器 / 调度器造一个绑定了当前运行环境的 TaskContext。"""
        if not self._resources_started:
            raise AppError("运行环境尚未启动（先 start_resources）")
        return TaskContext(
            capture=self.capture,  # type: ignore[arg-type]
            input_=self.input,  # type: ignore[arg-type]
            config=self.config,
            logger=TaskLogger("scheduler"),
            template_dir=TEMPLATE_DIR,
            frame_source=self.frames,
            run_id=run_id,
        )

    # ── 旧入口：运行环境 + 任务 + 调度器（CLI / 脚本用）──────────────────
    def locate(self) -> WindowInfo:
        prof = AZUR_PROMILIA.__class__(
            name=AZUR_PROMILIA.name,
            exe_names=tuple(self.config.window.exe_names),
            title_keywords=tuple(self.config.window.title_keywords),
            class_names=tuple(self.config.window.class_names),
            path_hints=tuple(getattr(self.config.window, "path_hints", []) or []),
        )
        w = find_game_window(prof)
        if w is None:
            raise AppError("没有找到《蓝色星原：旅谣》的窗口，请先启动游戏并保持窗口化运行")
        if w.is_minimized:
            api.user32.ShowWindow(w.hwnd, 9)  # SW_RESTORE
            import time

            time.sleep(0.8)
        return w

    def start(self, run_once: bool = False) -> None:
        if self._started:
            return
        self.start_resources()
        tasks = self._build_tasks()
        if not tasks:
            self.stop_resources()
            raise AppError("没有启用的任务")

        def ctx_factory() -> TaskContext:
            return self.new_context()

        self.scheduler = Scheduler(tasks, ctx_factory, on_event=self._on_event,
                                   gate=self._gate)
        self.scheduler.start(run_once=run_once)
        self._started = True
        self._setup_hotkeys()

    # ── 门禁：下载/更新中不跑任务 ────────────────────────────────────────
    def _gate(self) -> tuple[bool, str]:
        """游戏在下载或更新时，所有任务都该等着。

        判定用 `install_state.check_install()`：它看主程序在不在、
        文件在不在长大、窗口出不出现。下载中返回 (False, 原因)。
        """
        try:
            from .config import CONFIG_DIR

            import yaml

            hints = []
            path = os.path.join(CONFIG_DIR, "app.yaml")
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                hints = (data.get("window") or {}).get("path_hints") or []
            from .install_state import check_install

            roots = hints or None
            st = check_install(roots[0] if roots else None,
                               measure_download=True, download_window=2.0)
            self.install_state = st
            return st.ready, ("" if st.ready else st.describe())
        except Exception as e:  # noqa: BLE001
            log.debug("门禁检测异常: %s", e)
            return True, ""

    # ── 全局热键 ────────────────────────────────────────────────────────
    def _setup_hotkeys(self, handlers: Optional[dict] = None) -> None:
        """注册全局热键。

        ``handlers`` 给定时用调用方提供的 start/stop/pause/screenshot 回调
        （协调器）；不给时退回旧行为——绑到 ``self.scheduler``。
        """
        cfg = getattr(self.config, "hotkey", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return
        if handlers is None:
            if self.scheduler is not None:
                handlers = {
                    "start": lambda: self.scheduler.resume(),
                    "stop": self.stop,
                    "pause": lambda: (self.scheduler.resume()
                                      if self.scheduler.paused else self.scheduler.pause()),
                    "screenshot": lambda: self.snapshot("hotkey"),
                }
            else:
                handlers = {}
        try:
            from .hotkey import HotkeyManager

            self.hotkeys = HotkeyManager(on_error=lambda m: log.warning("热键: %s", m))
            if handlers.get("start") is not None:
                self.hotkeys.register(cfg.start, handlers["start"])
            if handlers.get("stop") is not None:
                self.hotkeys.register(cfg.stop, handlers["stop"])
            if handlers.get("pause") is not None:
                self.hotkeys.register(cfg.pause, handlers["pause"])
            if handlers.get("screenshot") is not None:
                self.hotkeys.register(cfg.screenshot, handlers["screenshot"])
            self.hotkeys.start()
            log.info("热键已注册: %s", ", ".join(self.hotkeys.registered) or "（无）")
        except Exception as e:  # noqa: BLE001
            log.warning("热键初始化失败（不影响主功能）: %s", e)

    def stop(self) -> None:
        if self.scheduler:
            try:
                self.scheduler.stop()
            except Exception:  # noqa: BLE001
                pass
            self.scheduler = None
        self.stop_resources()
        self._started = False

    @property
    def is_running(self) -> bool:
        return bool(self.scheduler and self.scheduler.is_running)

    # ── 任务装配 ────────────────────────────────────────────────────────
    def _build_tasks(self):
        from .tasks.registry import build_tasks

        return build_tasks(self.config, only=self.only_tasks)

    def _on_event(self, ev: SchedulerEvent) -> None:
        # 每次任务执行产出统一记录（name/run_id/start/end/verb/message/stats）写 session
        if ev.kind == "finish":
            record_event_to_session(self.session, ev)
        if self.on_event:
            self.on_event(ev)
        else:
            log.info("[%s] %s %s", ev.kind, ev.task, ev.message)

    # ── 工具 ────────────────────────────────────────────────────────────
    def snapshot(self, name: str = "snapshot.png") -> str:
        if not self.capture:
            raise AppError("尚未启动")
        return self.capture.save_debug(name)
