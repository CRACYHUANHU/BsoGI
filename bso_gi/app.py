"""应用装配：把抓图、输入、任务、调度器接起来。

GUI 和 CLI 都只跟 App 打交道。
"""
from __future__ import annotations

import logging
import os
from typing import Callable, Optional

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

    # ── 生命周期 ────────────────────────────────────────────────────────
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
        ensure_dirs()
        api.set_process_dpi_aware()

        self.window = self.locate()
        log.info("锁定窗口: %s", self.window.describe())

        self.capture = ScreenCapture(self.window.hwnd, backend=self.capture_backend)
        self.capture.start()
        log.info("抓图后端: %s", self.capture.backend.name if self.capture.backend else "?")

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

        tasks = self._build_tasks()
        if not tasks:
            raise AppError("没有启用的任务")

        def ctx_factory() -> TaskContext:
            return TaskContext(
                capture=self.capture,  # type: ignore[arg-type]
                input_=self.input,  # type: ignore[arg-type]
                config=self.config,
                logger=TaskLogger("scheduler"),
                template_dir=TEMPLATE_DIR,
                stop_check=lambda: self.scheduler is not None and not self.scheduler.is_running,
                frame_source=self.frames,
            )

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
    def _setup_hotkeys(self) -> None:
        cfg = getattr(self.config, "hotkey", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return
        try:
            from .hotkey import HotkeyManager

            self.hotkeys = HotkeyManager(on_error=lambda m: log.warning("热键: %s", m))
            if self.scheduler is not None:
                self.hotkeys.register(cfg.start, lambda: self.scheduler.resume())
                self.hotkeys.register(cfg.stop, self.stop)
                self.hotkeys.register(cfg.pause, lambda: (
                    self.scheduler.resume() if self.scheduler.paused else self.scheduler.pause()))
            self.hotkeys.register(cfg.screenshot, lambda: self.snapshot("hotkey"))
            self.hotkeys.start()
            log.info("热键已注册: %s", ", ".join(self.hotkeys.registered) or "（无）")
        except Exception as e:  # noqa: BLE001
            log.warning("热键初始化失败（不影响主功能）: %s", e)

    def stop(self) -> None:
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
        if self.scheduler:
            self.scheduler.stop()
        if self.input:
            self.input.close()
        if self.capture:
            self.capture.stop()
        self._started = False

    @property
    def is_running(self) -> bool:
        return bool(self.scheduler and self.scheduler.is_running)

    # ── 任务装配 ────────────────────────────────────────────────────────
    def _build_tasks(self):
        from .tasks.registry import build_tasks

        return build_tasks(self.config, only=self.only_tasks)

    def _on_event(self, ev: SchedulerEvent) -> None:
        # 记进会话账本，GUI 和之后的复盘都用它
        if ev.kind in ("finish", "error"):
            try:
                secs = float(ev.stats.get("_seconds", 0.0)) if ev.stats else 0.0
            except Exception:  # noqa: BLE001
                secs = 0.0
            try:
                self.session.record(
                    ev.task,
                    ev.result.verb.value if ev.result else ev.kind,
                    ev.message,
                    seconds=secs,
                    stats={k: v for k, v in (ev.stats or {}).items() if not k.startswith("_")},
                )
            except Exception:  # noqa: BLE001
                log.debug("会话记录写入失败", exc_info=True)
        if self.on_event:
            self.on_event(ev)
        else:
            log.info("[%s] %s %s", ev.kind, ev.task, ev.message)

    # ── 工具 ────────────────────────────────────────────────────────────
    def snapshot(self, name: str = "snapshot.png") -> str:
        if not self.capture:
            raise AppError("尚未启动")
        return self.capture.save_debug(name)
