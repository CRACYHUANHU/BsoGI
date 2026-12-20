"""掉线 / 崩溃 / 卡死恢复（一条龙运行中）。

- 游戏窗口消失：记日志 → 走 open_game 重新拉起（最多 N 次，由 Coordinator 回调执行）；
- 窗口在但画面连续 X 秒完全不变且流程在等待：记日志 → 按一次 ESC（复用 nudge 语义）。

配置读 configs/app.yaml 的 ``recovery:`` 段：
    recovery:
      enabled: true
      max_restarts: 1        # 一条龙最多重新拉起几次
      stall_seconds: 20      # 画面连续不变多少秒算卡住
      poll_seconds: 1.0      # 检查间隔
      nudge_max: 2           # 每次卡住最多按几次 ESC
      nudge_cooldown: 10     # 两次 ESC 至少间隔多少秒
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

log = logging.getLogger("bso_gi.recovery")


@dataclass
class RecoveryPolicy:
    enabled: bool = True
    max_restarts: int = 1
    stall_seconds: float = 20.0
    frame_diff_threshold: float = 0.002
    poll_seconds: float = 1.0
    nudge_max: int = 2
    nudge_cooldown: float = 10.0
    relaunch_cooldown: float = 5.0

    @classmethod
    def from_dict(cls, data: Any) -> "RecoveryPolicy":
        d = data if isinstance(data, dict) else {}
        pol = cls()
        try:
            if "enabled" in d:
                pol.enabled = bool(d.get("enabled"))
            if d.get("max_restarts") is not None:
                pol.max_restarts = max(0, int(d.get("max_restarts")))
            if d.get("stall_seconds") is not None:
                pol.stall_seconds = max(1.0, float(d.get("stall_seconds")))
            if d.get("frame_diff_threshold") is not None:
                pol.frame_diff_threshold = max(0.0, float(d.get("frame_diff_threshold")))
            if d.get("poll_seconds") is not None:
                pol.poll_seconds = max(0.1, float(d.get("poll_seconds")))
            if d.get("nudge_max") is not None:
                pol.nudge_max = max(0, int(d.get("nudge_max")))
            if d.get("nudge_cooldown") is not None:
                pol.nudge_cooldown = max(0.0, float(d.get("nudge_cooldown")))
        except (TypeError, ValueError):
            pass
        return pol


def load_recovery_policy(config_dir: Optional[str] = None) -> RecoveryPolicy:
    """读 configs/app.yaml 的 recovery 段；读不到用默认值（enabled=True）。"""
    try:
        from .config import CONFIG_DIR, read_yaml
        base = os.path.abspath(config_dir) if config_dir else CONFIG_DIR
        data = read_yaml(os.path.join(base, "app.yaml"), None) or {}
        if isinstance(data, dict):
            return RecoveryPolicy.from_dict(data.get("recovery"))
    except Exception:  # noqa: BLE001
        log.debug("读取 recovery 配置失败，用默认值", exc_info=True)
    return RecoveryPolicy()


def frame_signature(image: Any, *, grid: tuple[int, int] = (32, 18)) -> Any:
    """把一帧压成可比较的小签名（numpy uint8 数组）；无 numpy/坏图返回 None。"""
    if image is None:
        return None
    try:
        import numpy as np
        arr = np.asarray(image)
        if arr.ndim == 2:
            arr = arr[:, :, None]
        if arr.ndim != 3 or arr.size == 0:
            return None
        h, w = arr.shape[:2]
        gh, gw = grid
        ys = np.linspace(0, h - 1, gh).astype(int)
        xs = np.linspace(0, w - 1, gw).astype(int)
        small = arr[np.ix_(ys, xs)][:, :, :3]
        if small.dtype != np.uint8:
            small = np.clip(small, 0, 255).astype(np.uint8)
        return small.copy()
    except Exception:  # noqa: BLE001
        return None


def frame_diff(a: Any, b: Any) -> float:
    """两帧签名的平均像素差（0-255）；不可比返回 1.0（当作有变化，不误判卡死）。"""
    if a is None or b is None:
        return 1.0
    if not isinstance(a, bytes) and not isinstance(b, bytes) and getattr(a, "shape", None) == (None,):
        return 1.0
    try:
        if isinstance(a, bytes) or isinstance(b, bytes):
            if isinstance(a, bytes) and isinstance(b, bytes) and len(a) == len(b) and a:
                return sum(abs(x - y) for x, y in zip(a, b)) / float(len(a))
            return 1.0
        import numpy as np
        if a.shape != b.shape:
            return 1.0
        return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())
    except Exception:  # noqa: BLE001
        return 1.0


def frames_changed(a: Any, b: Any, threshold: float = 0.002) -> bool:
    """签名是否算“画面变了”：平均像素差的相对比例 > threshold。"""
    if a is None or b is None:
        return True
    try:
        return (frame_diff(a, b) / 255.0) > float(threshold)
    except Exception:  # noqa: BLE001
        return True


class RecoveryWatcher:
    """一条龙运行中的看门狗：窗口消失重新拉起；画面长时间不变按一次 ESC。

    ``tick()`` 是纯状态机，可注入 clock/frame 做单测；``start()/stop()`` 起后台线程。
    """

    def __init__(self, *, window_alive: Callable[[], bool],
                 relaunch: Callable[[], Any],
                 frame_getter: Optional[Callable[[], Any]] = None,
                 is_waiting: Optional[Callable[[], bool]] = None,
                 nudge: Optional[Callable[[], Any]] = None,
                 policy: Optional[RecoveryPolicy] = None,
                 logger: Optional[Any] = None,
                 clock: Callable[[], float] = time.monotonic,
                 on_event: Optional[Callable[[dict], None]] = None):
        self.window_alive = window_alive
        self.relaunch = relaunch
        self.frame_getter = frame_getter
        self.is_waiting = is_waiting or (lambda: True)
        self.nudge = nudge
        self.policy = policy or RecoveryPolicy()
        self.log = logger or log
        self.clock = clock
        self.on_event = on_event
        self.restarts = 0
        self.nudges = 0
        self.window_lost_count = 0
        self.stall_nudge_count = 0
        self._last_relaunch: Optional[float] = None
        self._last_sig: Any = None
        self._last_change: Optional[float] = None
        self._last_nudge: Optional[float] = None
        self._window_dead = False
        self._exhausted_logged = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_action = ""

    # ── 事件 ────────────────────────────────────────────────────────────
    def _emit(self, action: str, message: str, **extra: Any) -> None:
        ev = {"action": action, "message": message, **extra}
        try:
            if self.on_event is not None:
                self.on_event(ev)
        except Exception:  # noqa: BLE001
            pass

    # ── 状态机 ──────────────────────────────────────────────────────────
    def tick(self) -> str:
        now = float(self.clock())
        pol = self.policy
        # 1) 窗口消失 → 重新拉起 open_game（最多 max_restarts 次）
        try:
            alive = bool(self.window_alive())
        except Exception:  # noqa: BLE001
            alive = False
        if not alive:
            self._last_sig = None
            self._last_change = None
            if not self._window_dead:
                self._window_dead = True
                self.window_lost_count += 1
                self.log.warning("恢复：游戏窗口消失（第 %d 次）", self.window_lost_count)
                self._emit("window_lost", "游戏窗口消失")
            if self.restarts < pol.max_restarts:
                if self._last_relaunch is None or (now - self._last_relaunch) >= pol.relaunch_cooldown:
                    self.restarts += 1
                    self._last_relaunch = now
                    msg = f"恢复：游戏窗口消失 → 走 open_game 重新拉起（第 {self.restarts}/{pol.max_restarts} 次）"
                    self.log.warning(msg)
                    self._emit("relaunch", msg, attempt=self.restarts, max=pol.max_restarts)
                    try:
                        ok = bool(self.relaunch())
                    except Exception as e:  # noqa: BLE001
                        ok = False
                        self.log.warning("恢复：重新拉起失败：%s", e)
                    self.last_action = "relaunch" if ok else "relaunch_failed"
                    return self.last_action
                return "window_lost_wait"
            if not self._exhausted_logged:
                self._exhausted_logged = True
                msg = f"恢复：已重新拉起 {self.restarts} 次（上限 {pol.max_restarts}），放弃继续拉起"
                self.log.warning(msg)
                self._emit("relaunch_exhausted", msg)
            self.last_action = "window_lost"
            return "window_lost"
        if self._window_dead:
            self._window_dead = False
            self._exhausted_logged = False
            self.log.info("恢复：游戏窗口已恢复")
            self._emit("window_back", "游戏窗口已恢复")

        # 2) 窗口在但画面连续不动 → 按一次 ESC（nudge 语义，有冷却与次数上限）
        if not self.is_waiting():
            self._last_sig = None
            self._last_change = None
            self.last_action = "idle"
            return "idle"
        sig = None
        if self.frame_getter is not None:
            try:
                sig = frame_signature(self.frame_getter())
            except Exception:  # noqa: BLE001
                sig = None
        if sig is None:
            self.last_action = "no_frame"
            return "no_frame"
        if self._last_sig is None or frames_changed(self._last_sig, sig, pol.frame_diff_threshold):
            self._last_sig = sig
            self._last_change = now
            self.last_action = "changed"
            return "changed"
        unchanged = now - (self._last_change if self._last_change is not None else now)
        if unchanged < pol.stall_seconds:
            self.last_action = "stall"
            return "stall"
        if self.nudges >= pol.nudge_max:
            self.last_action = "stall"
            return "stall"
        if self._last_nudge is not None and (now - self._last_nudge) < pol.nudge_cooldown:
            self.last_action = "stall"
            return "stall"
        self.nudges += 1
        self.stall_nudge_count += 1
        self._last_nudge = now
        self._last_change = now
        msg = f"恢复：画面连续 {unchanged:.1f}s 完全不变 → 按一次 ESC（nudge，第 {self.nudges}/{pol.nudge_max} 次）"
        self.log.warning(msg)
        self._emit("stall_nudge", msg, unchanged=unchanged, count=self.nudges, max=pol.nudge_max)
        try:
            if self.nudge is not None:
                self.nudge()
        except Exception as e:  # noqa: BLE001
            self.log.warning("恢复：nudge ESC 失败：%s", e)
        self.last_action = "nudge"
        return "nudge"

    # ── 线程 ────────────────────────────────────────────────────────────
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.debug("恢复看门狗 tick 异常", exc_info=True)
            self._stop.wait(max(0.1, float(self.policy.poll_seconds)))

    def start(self) -> "RecoveryWatcher":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="recovery-watcher")
        self._thread.start()
        return self

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=timeout)
        self._thread = None

    def snapshot(self) -> dict:
        return {
            "running": bool(self._thread is not None and self._thread.is_alive()),
            "restarts": self.restarts,
            "max_restarts": self.policy.max_restarts,
            "window_lost": self.window_lost_count,
            "nudges": self.nudges,
            "stall_nudge": self.stall_nudge_count,
            "last_action": self.last_action,
        }
