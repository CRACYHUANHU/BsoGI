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
import weakref
from typing import Any, Callable, Optional

from .capture import ScreenCapture
from .config import AppConfig, ROOT, TEMPLATE_DIR, ensure_dirs
from .input import InputController
from .logger import TaskLogger
from .session import SessionStore
from .tasks.base import TaskContext
from .tasks.scheduler import Scheduler, SchedulerEvent
from .win32 import api
from .win32.window import (
    AZUR_PROMILIA,
    GameProfile,
    WindowInfo,
    find_game_window,
    list_candidate_windows,
    pick_window_by_title,
    window_from_hwnd,
)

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
        #: 由本 App 创建的 TaskContext（weakref）——窗口重绑时把它们改指向新 capture / input
        self._contexts: list[Any] = []
        self._last_choice_sig: Optional[tuple] = None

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
                self._remember_window(self.window)
                self._log_coordinate_env(self.window)
                # capture / 帧缓冲 / input 的创建抽到 _create_binding（窗口切换重绑也用它）
                self.capture, self.frames, self.input = self._create_binding(self.window)
                self._resources_started = True
            except Exception:
                self._release_resources()
                raise
        if hotkey_handlers:
            self._setup_hotkeys(hotkey_handlers)
        return self

    @staticmethod
    def _stop_binding(capture: Any, frames: Any, input_: Any) -> None:
        """停掉一组 capture / 帧缓冲 / input（不抛异常；顺序：帧缓冲 → input → capture）。"""
        if frames is not None:
            try:
                frames.stop()
            except Exception:  # noqa: BLE001
                pass
        if input_ is not None:
            try:
                input_.close()
            except Exception:  # noqa: BLE001
                pass
        if capture is not None:
            try:
                capture.stop()
            except Exception:  # noqa: BLE001
                pass

    def _log_coordinate_env(self, window: WindowInfo) -> None:
        """把坐标换算依赖的环境写进日志（DPI 感知 / 缩放 / 虚拟桌面 / 客户区）。"""
        try:
            from .input.coords import (
                coordinate_env,
                coordinate_env_warnings,
                describe_coordinate_env,
            )
            env = coordinate_env(int(window.hwnd))
            log.info("坐标环境: %s", describe_coordinate_env(env))
            for w in coordinate_env_warnings(env):
                log.warning("坐标环境: %s", w)
        except Exception as e:  # noqa: BLE001
            log.debug("坐标环境检查失败: %s", e)

    def _create_binding(self, window: WindowInfo):
        """按窗口新建 capture / 帧缓冲 / input；失败时清理已建部分再抛出。"""
        capture = None
        frames = None
        input_ = None
        try:
            capture = ScreenCapture(window.hwnd, backend=self.capture_backend)
            capture.start()
            log.info("抓图后端: %s",
                     capture.backend.name if getattr(capture, "backend", None) else "?")
            # 后台持续抓帧：任务里高频取帧时不重复调后端
            from .capture.buffer import FrameBuffer

            frames = FrameBuffer(capture, max_age=0.12, background=True,
                                 interval=0.04).start()
            input_ = InputController(
                window.hwnd,
                backend=self.input_backend,
                focus_on_demand=self.config.input.focus_on_demand,
                key_mode=getattr(self.config.input, "key_mode", "vk"),
            )
            input_.start()
        except Exception:
            self._stop_binding(capture, frames, input_)
            raise
        return capture, frames, input_

    def _release_resources(self) -> None:
        """释放运行环境（不抛异常）。"""
        if getattr(self, "hotkeys", None) is not None:
            try:
                self.hotkeys.stop()
            except Exception:  # noqa: BLE001
                pass
            self.hotkeys = None
        self._stop_binding(getattr(self, "capture", None), getattr(self, "frames", None),
                           getattr(self, "input", None))
        self.capture = None
        self.frames = None
        self.input = None
        self.window = None
        self._resources_started = False

    def stop_resources(self) -> None:
        """停掉运行环境（热键 / 帧缓冲 / 输入 / 抓图）。调度器不在这里管。"""
        with self._resources_lock:
            self._release_resources()

    def window_alive(self) -> bool:
        """当前绑定的窗口还在不在（协调器据此判断是否释放 App / 重建）。"""
        w = self.window
        if w is None:
            return False
        try:
            return bool(api.user32.IsWindow(int(w.hwnd)))
        except Exception:  # noqa: BLE001
            return False

    # ── 窗口选择 / 变化跟随 ──────────────────────────────────────────────
    def _profile(self) -> GameProfile:
        wcfg = self.config.window
        return GameProfile(
            name=AZUR_PROMILIA.name,
            exe_names=tuple(wcfg.exe_names),
            title_keywords=tuple(wcfg.title_keywords),
            class_names=tuple(wcfg.class_names),
            path_hints=tuple(getattr(wcfg, "path_hints", []) or []),
        )

    def _log_choice(self, message: str, signature: tuple) -> None:
        """窗口选择日志：同一选择只打一次（不每个轮询 / 每个任务都刷）。"""
        if getattr(self, "_last_choice_sig", None) == signature:
            return
        self._last_choice_sig = signature
        log.info("%s", message)

    def _remember_window(self, window: Optional[WindowInfo]) -> None:
        """记住上次成功的窗口句柄（app.yaml window.hwnd）；失败只记 debug，不影响流程。"""
        if window is None or getattr(self, "dry_run", False):
            return
        try:
            if not getattr(self.config.window, "remember_last", True):
                return
            from .config import atomic_write_yaml, read_yaml
            from .paths import CONFIG_DIR
            path = os.path.join(CONFIG_DIR, "app.yaml")
            data = read_yaml(path, default=None)
            if not isinstance(data, dict):
                return
            win = data.setdefault("window", {})
            if not isinstance(win, dict):
                return
            if int(win.get("hwnd", 0) or 0) == int(window.hwnd):
                return
            win["hwnd"] = int(window.hwnd)
            atomic_write_yaml(path, data)
            log.info("窗口选择：已记住 window.hwnd=0x%X → configs/app.yaml", int(window.hwnd))
        except Exception:  # noqa: BLE001
            log.debug("记住窗口句柄失败", exc_info=True)

    def _resolve_target_window(self) -> Optional[WindowInfo]:
        """选目标窗口：优先 configs/app.yaml 的 window.hwnd（有效且是游戏窗口），失效回退自动查找。"""
        prof = self._profile()
        title_match = str(getattr(self.config.window, "title_match", "") or "").strip()
        if title_match:
            try:
                cands = list_candidate_windows(prof)
            except Exception:  # noqa: BLE001
                cands = []
            picked = pick_window_by_title(cands, title_match)
            if picked is not None:
                self._log_choice(
                    f"窗口选择：按标题匹配「{title_match}」→ {picked.describe()}",
                    ("title", title_match, int(picked.hwnd)))
                return picked
            self._log_choice(
                f"窗口选择：没有标题含「{title_match}」的游戏窗口（候选 {len(cands)} 个），回退其它规则",
                ("title-miss", title_match, int(getattr(getattr(self, "window", None), "hwnd", 0) or 0)))
        saved = 0
        try:
            saved = int(getattr(self.config.window, "hwnd", 0) or 0)
        except (TypeError, ValueError):
            saved = 0
        if saved > 0:
            w = window_from_hwnd(saved, prof)
            if w is not None:
                self._log_choice(
                    f"窗口选择：用 configs/app.yaml 的 window.hwnd=0x{saved:X} — "
                    f"{w.describe()}（{w.reason}）",
                    ("app.yaml", saved, int(w.hwnd), w.reason))
                return w
            self._log_choice(
                f"窗口选择：configs/app.yaml 的 window.hwnd=0x{saved:X} 已失效或不是游戏窗口，"
                f"回退自动查找",
                ("invalid-hwnd", saved))
        w = find_game_window(prof)
        if w is not None:
            self._log_choice(f"窗口选择：自动查找 → {w.describe()}（{w.reason}）",
                             ("auto", int(w.hwnd), w.reason))
        else:
            self._log_choice("窗口选择：自动查找没有找到《蓝色星原：旅谣》的窗口",
                             ("none", saved))
        return w

    def _update_contexts(self) -> None:
        """窗口重绑后把本 App 创建的 TaskContext 改指向新 capture / input / 帧缓冲（保持 ctx 可用）。"""
        alive_refs = []
        for ref in list(self._contexts):
            ctx = ref() if callable(ref) else ref
            if ctx is None:
                continue
            alive_refs.append(ref)
            try:
                ctx.capture = self.capture
                ctx.input = self.input
                ctx.frame_source = self.frames
                inv = getattr(ctx, "invalidate", None)
                if callable(inv):
                    inv()
            except Exception:  # noqa: BLE001
                log.debug("更新 TaskContext 绑定失败", exc_info=True)
        self._contexts = alive_refs

    def rebind_window(self, window: Optional[WindowInfo] = None, *,
                      reason: str = "") -> bool:
        """窗口变了就重绑：新窗口 hwnd 与当前不同 → 重建 capture / 帧缓冲 / input。

        - ``window`` 不给时自动找目标窗口（app.yaml window.hwnd 有效 → 它；否则自动查找）；
        - 找不到目标 / hwnd 相同 → 返回 False（同一窗口只刷新信息）；
        - 已创建的 TaskContext 会一并改指向新对象（旧 ctx 继续可用）；
        - 新绑定建好后才停旧绑定（新绑定失败时旧绑定保持不动，异常向上抛）。
        """
        with self._resources_lock:
            target = window if window is not None else self._resolve_target_window()
            if target is None:
                return False
            old = self.window
            if old is not None and int(old.hwnd) == int(target.hwnd):
                self.window = target
                return False
            if not self._resources_started:
                self.window = target
                return False
            capture, frames, input_ = self._create_binding(target)
            old_capture, old_frames, old_input = self.capture, self.frames, self.input
            self.capture, self.frames, self.input, self.window = capture, frames, input_, target
            self._stop_binding(old_capture, old_frames, old_input)
            self._remember_window(target)
            self._log_coordinate_env(target)
            self._update_contexts()
            log.info("窗口切换%s：0x%X → 0x%X，已重建 capture / 帧缓冲 / input（%s）",
                     f"（{reason}）" if reason else "",
                     int(old.hwnd) if old is not None else 0, int(target.hwnd),
                     target.describe())
            return True

    def ensure_window_binding(self) -> bool:
        """窗口变化跟随：目标窗口 hwnd 变了（或旧窗口失效但新窗口已出现）就重绑，返回是否重绑。

        找不到目标窗口 / 还是同一个 → False。旧窗口失效且没有新窗口时返回 False，
        由 coordinator 走现有的「窗口消失 → 释放旧 App → 下次重建」逻辑。
        """
        if not self._resources_started:
            return False
        target = self._resolve_target_window()
        if target is None:
            return False
        if self.window is not None and int(target.hwnd) == int(self.window.hwnd):
            self.window = target
            return False
        try:
            return self.rebind_window(target, reason="window changed")
        except Exception as e:  # noqa: BLE001
            log.warning("窗口重绑失败: %s", e)
            return False

    def new_context(self, run_id: str = "") -> TaskContext:
        """给协调器 / 调度器造一个绑定了当前运行环境的 TaskContext。

        会先检查一次窗口是否换了：换了就重绑到新窗口（新 ctx 直接用新 capture/input）；
        旧 ctx 也会被同步更新。登记 weakref，窗口重绑时统一刷新。
        """
        if not self._resources_started:
            raise AppError("运行环境尚未启动（先 start_resources）")
        try:
            self.ensure_window_binding()
        except Exception:  # noqa: BLE001
            log.debug("new_context: 窗口变化检查失败", exc_info=True)
        ctx = TaskContext(
            capture=self.capture,  # type: ignore[arg-type]
            input_=self.input,  # type: ignore[arg-type]
            config=self.config,
            logger=TaskLogger("scheduler"),
            template_dir=TEMPLATE_DIR,
            frame_source=self.frames,
            run_id=run_id,
        )
        try:
            self._contexts = [r for r in self._contexts if r() is not None]
            self._contexts.append(weakref.ref(ctx))
        except Exception:  # noqa: BLE001
            pass
        return ctx

    # ── 旧入口：运行环境 + 任务 + 调度器（CLI / 脚本用）──────────────────
    def locate(self) -> WindowInfo:
        """定位游戏窗口：优先 app.yaml 的 window.hwnd（有效且是游戏窗口），失效回退自动查找。"""
        w = self._resolve_target_window()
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
            if handlers.get("continue_route") is not None and getattr(cfg, "continue_route", ""):
                self.hotkeys.register(cfg.continue_route, handlers["continue_route"])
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
