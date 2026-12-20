"""输入后端统一入口 + 自动探测。

三个后端各有优劣，用探测（probe）实测哪一个对**当前这个游戏窗口**真的有效，
结果写进配置，下次直接复用。

探测方法（不碰游戏内任何有副作用的东西）：
1. **键盘**：在游戏窗口上发一个「无功能键」，比如 F13 或者 NumLock 的按下/抬起，
   然后读 `GetAsyncKeyState` 确认系统真的收到了 —— 这一步只能验证 SendInput 通道通不通，
   不能验证游戏认不认。
2. **到游戏的投递**：用 PostMessage 发 `WM_MOUSEMOVE`，读游戏的返回值（PostMessage 不返回确认），
   所以退而求其次：发完之后看游戏画面有没有任何变化（转场/提示），以及
   `SendMessageTimeout` 有没有超时（超时说明游戏消息循环卡死 = 消息没被处理）。
3. **前台判权**：SendInput 的前提是游戏在前台，探测时检查 `GetForegroundWindow`。

由于"游戏认不认"只有实机才能确认，探测结果分三级：
- ``ok``：通道通，且游戏消息循环有响应
- ``untested``：通道通，但游戏侧无法验证（需要用户跑一次自检）
- ``failed``：通道不通

上层拿到 ``untested`` 时应当跑一次安全的动作（比如打开/关闭一个菜单）再落定。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional

from ..win32 import api
from .base import Capabilities, InputBackend, InputError
from .gamepad import GamepadBackend
from .postmessage import PostMessageBackend
from .sendinput import SendInputBackend

log = logging.getLogger(__name__)

BACKEND_NAMES: dict[str, type[InputBackend]] = {
    "postmessage": PostMessageBackend,
    "sendinput": SendInputBackend,
    "gamepad": GamepadBackend,
}

# 自动选择的偏好顺序：后台静默 → 前台真实 → 手柄
AUTO_ORDER: tuple[str, ...] = ("postmessage", "sendinput", "gamepad")


@dataclass
class ProbeResult:
    backend: str
    ok: bool
    status: str = "untested"  # ok / untested / failed
    detail: str = ""
    latency_ms: float = 0.0


def create_backend(name: str, hwnd: int, **kwargs) -> InputBackend:
    cls = BACKEND_NAMES.get(name)
    if cls is None:
        raise InputError(f"未知输入后端: {name}（可选 {list(BACKEND_NAMES)}）")
    return cls(hwnd, **kwargs)


def create_sendinput(hwnd: int, key_mode: str = "vk", **kwargs) -> InputBackend:
    """单独构造 sendinput 后端，指定按键模式。

    用途：`self_check` 和 `probe-input` 需要**挨个试** vk / scancode / both，
    找出游戏到底认哪一种。
    """
    from .sendinput import SendInputBackend

    return SendInputBackend(hwnd, key_mode=key_mode, **kwargs)


def available_backends() -> list[str]:
    return [n for n, c in BACKEND_NAMES.items() if c.is_available()]


def _vigem_running() -> bool:
    """ViGEmBus 服务是否在跑（快速判定，失败不抛）。"""
    try:
        import subprocess

        r = subprocess.run(["sc", "query", "ViGEmBus"], capture_output=True,
                           text=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "RUNNING" in (r.stdout or "")
    except Exception:  # noqa: BLE001
        return False


def probe_backend(name: str, hwnd: int, *, foreground: bool = True) -> ProbeResult:
    """探测一个后端是否可用。

    Args:
        name: 后端名
        hwnd: 游戏窗口
        foreground: 是否把窗口提到前台再测（SendInput 需要）
    """
    import time

    cls = BACKEND_NAMES.get(name)
    if cls is None:
        return ProbeResult(name, False, "failed", "未知后端")

    # 1. 依赖检查
    if not cls.is_available():
        return ProbeResult(name, False, "failed", "依赖缺失（gamepad 需要 vgamepad + ViGEmBus）")

    # 2. 窗口检查
    if not api.user32.IsWindow(hwnd):
        return ProbeResult(name, False, "failed", "窗口句柄无效")

    # 3. SendInput 额外：必须在前台
    was_foreground = api.is_foreground(hwnd)
    if name == "sendinput" and foreground:
        if not was_foreground:
            api.try_set_foreground(hwnd)
            time.sleep(0.15)

    be: Optional[InputBackend] = None
    try:
        be = create_backend(name, hwnd)
        be.start()
    except Exception as e:  # noqa: BLE001
        return ProbeResult(name, False, "failed", f"start 失败: {e}")

    try:
        t0 = time.perf_counter()

        if name == "postmessage":
            # 游戏消息循环是否响应
            import ctypes
            import ctypes.wintypes as wt

            from ..win32.defines import WM_GETDLGCODE

            res = ctypes.c_size_t(0)
            ret = api.user32.SendMessageTimeoutW(
                hwnd, WM_GETDLGCODE, 0, 0, 0x0002, 500, ctypes.byref(res)
            )  # SMTO_ABORTIFHUNG
            latency = (time.perf_counter() - t0) * 1000
            if ret == 0:
                return ProbeResult(name, False, "failed", "游戏消息循环无响应（SendMessageTimeout 超时）", latency)
            return ProbeResult(name, True, "untested", "消息循环正常，游戏是否接受投递需实机自检", latency)

        if name == "sendinput":
            if not api.is_foreground(hwnd):
                return ProbeResult(name, False, "failed", "无法把游戏提到前台")
            # 用一个无害的键验证通道：先按下 F24（多数键盘没有，不会触发游戏功能）
            import time as _t

            vk = 0x87  # F24，几乎不可能绑定游戏功能
            be.key_down(vk)
            _t.sleep(0.02)
            be.key_up(vk)
            latency = (time.perf_counter() - t0) * 1000
            return ProbeResult(name, True, "untested", "通道可用，需实机自检确认游戏响应", latency)

        if name == "gamepad":
            latency = (time.perf_counter() - t0) * 1000
            detail = "虚拟手柄已创建（会出现在系统设备列表）"
            if not _vigem_running():
                detail = "虚拟手柄已创建，但 ViGEmBus 服务似乎没在跑"
            return ProbeResult(name, True, "ok", detail, latency)

        return ProbeResult(name, False, "failed", "未实现的探测分支")
    except Exception as e:  # noqa: BLE001
        return ProbeResult(name, False, "failed", f"探测异常: {e}")
    finally:
        if be is not None:
            try:
                be.close()
            except Exception:  # noqa: BLE001
                pass


def probe_all(hwnd: int, names: Optional[Iterable[str]] = None, foreground: bool = True) -> list[ProbeResult]:
    out: list[ProbeResult] = []
    for n in names or available_backends():
        r = probe_backend(n, hwnd, foreground=foreground)
        log.info("输入探测 %-12s %-9s %.1fms  %s", n, r.status, r.latency_ms, r.detail)
        out.append(r)
    return out


def pick_best(results: Iterable[ProbeResult], prefer: str = "") -> Optional[str]:
    """优先 ok > untested，同级别按 AUTO_ORDER 的先后。

    ``prefer`` 指定的后端会排到最前（比如用户手动指定）。
    """
    pool = [r for r in results if r.ok]
    if not pool:
        return None
    rank = {"ok": 0, "untested": 1, "failed": 2}
    pool.sort(key=lambda r: (
        0 if (prefer and r.backend == prefer) else 1,
        rank.get(r.status, 3),
        AUTO_ORDER.index(r.backend) if r.backend in AUTO_ORDER else 9,
    ))
    return pool[0].backend


class InputController:
    """对上层暴露的唯一输入对象。

    - 自动创建/切换后端
    - **自动兜底**：当前后端连续失败时，自动换下一个可用后端（这是关键——
      PostMessage 对某些游戏根本不生效，不兜底的话整个任务会一直空转）
    - 自动把窗口提到前台（SendInput 需要，可关掉）
    - 出错时释放所有按下的键
    """

    def __init__(self, hwnd: int, backend: str = "auto", focus_on_demand: bool = True,
                 auto_fallback: bool = True, max_failures: int = 3,
                 key_mode: str = "vk", auto_scale: bool = True,
                 reference_size: tuple[int, int] = (1920, 1080)):
        self.hwnd = hwnd
        self.backend_name = backend
        self.focus_on_demand = focus_on_demand
        self.auto_fallback = auto_fallback
        self.max_failures = max_failures
        self.key_mode = key_mode
        self.auto_scale = bool(auto_scale)
        self.reference_size = (int(reference_size[0]), int(reference_size[1]))
        self._last_focus_warning = 0.0
        self._backend: Optional[InputBackend] = None
        self._probe_results: list[ProbeResult] = []
        self._candidates: list[str] = []
        self._failures = 0
        self._fallbacks = 0

    def _make(self, name: str) -> InputBackend:
        if name == "sendinput":
            from .sendinput import SendInputBackend

            return SendInputBackend(self.hwnd, key_mode=self.key_mode)
        return create_backend(name, self.hwnd)

    @property
    def capabilities(self) -> Capabilities:
        if self._backend is None:
            return Capabilities()
        return self._backend.capabilities

    @property
    def backend(self) -> Optional[InputBackend]:
        return self._backend

    @property
    def fallback_count(self) -> int:
        return self._fallbacks

    def start(self) -> "InputController":
        if self._backend is not None:
            return self
        if self.backend_name == "auto":
            self._probe_results = probe_all(self.hwnd)
            usable = [p.backend for p in self._probe_results if p.ok]
            best = pick_best(self._probe_results)
            if best is None:
                raise InputError("没有可用的输入后端")
            self.backend_name = best
            # 其余可用后端排成备用队列
            self._candidates = [b for b in usable if b != best]
        else:
            self._candidates = []
        self._backend = self._make(self.backend_name)
        self._backend.start()
        log.info("输入后端已选定: %s（备用: %s）",
                 self.backend_name, ", ".join(self._candidates) or "无")
        return self

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def __enter__(self) -> "InputController":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    # ── 兜底切换 ────────────────────────────────────────────────────────
    def _on_action_error(self, err: Exception) -> None:
        self._failures += 1
        log.debug("输入失败 %d/%d: %s", self._failures, self.max_failures, err)

    def _maybe_fallback(self) -> bool:
        """连续失败过多就换后端。返回是否真的换了。"""
        if not self.auto_fallback or self._failures < self.max_failures:
            return False
        if not self._candidates:
            return False
        old = self.backend_name
        new = self._candidates.pop(0)
        try:
            if self._backend is not None:
                self._backend.close()
        except Exception:  # noqa: BLE001
            pass
        self._backend = self._make(new)
        self._backend.start()
        self.backend_name = new
        self._failures = 0
        self._fallbacks += 1
        log.warning("输入后端 %s 连续失败，已切到 %s", old, new)
        return True

    def _call(self, method: str, *args, **kwargs):
        """所有操作走这里：失败计数，超阈值自动换后端重试一次。"""
        if self._backend is None:
            self.start()
        assert self._backend is not None
        # 只有 SendInput 需要真实前台；postmessage 后台投递绝不抢焦点/移动鼠标
        if self.backend_name == "sendinput":
            self.ensure_focus()
        try:
            result = getattr(self._backend, method)(*args, **kwargs)
            self._failures = 0
            return result
        except InputError:
            raise
        except Exception as e:  # noqa: BLE001
            self._on_action_error(e)
            if self._maybe_fallback():
                try:
                    return getattr(self._backend, method)(*args, **kwargs)
                except Exception as e2:  # noqa: BLE001
                    self._on_action_error(e2)
                    raise InputError(f"{method} 失败（已换后端仍不行）: {e2}") from e2
            raise

    # ── 便捷操作 ────────────────────────────────────────────────────────
    def ensure_focus(self) -> bool:
        try:
            from ..win32 import api as _api
            if _api.user32.IsIconic(self.hwnd):
                log.warning("输入：游戏窗口已最小化（hwnd=0x%X），尝试恢复窗口", self.hwnd)
                _api.user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
                time.sleep(0.2)
        except Exception:  # noqa: BLE001
            pass
        if api.is_foreground(self.hwnd):
            return True
        if not self.focus_on_demand:
            log.debug("输入：游戏窗口不在前台（focus_on_demand=false，使用后台投递）")
            return False
        ok = api.try_set_foreground(self.hwnd)
        if not ok:
            now = time.monotonic()
            if now - getattr(self, "_last_focus_warning", 0.0) >= 5.0:
                self._last_focus_warning = now
                log.warning("输入：游戏窗口失焦且置前失败（hwnd=0x%X），SendInput 可能无效", self.hwnd)
        return ok

    # ── 分辨率适配 ──────────────────────────────────────────────────────
    def client_size(self) -> tuple[int, int]:
        """当前客户区尺寸；查询失败返回参考尺寸（等价于不缩放）。"""
        try:
            r = api.get_client_rect(self.hwnd)
            w, h = int(r.width), int(r.height)
            if w > 0 and h > 0:
                return w, h
        except Exception:  # noqa: BLE001
            pass
        return getattr(self, "reference_size", (1920, 1080))

    def map_point(self, x: int, y: int) -> tuple[int, int]:
        """参考坐标（1920x1080）→ 当前窗口客户区坐标；正好 1920x1080 原样返回。"""
        if not getattr(self, "auto_scale", True):
            return int(x), int(y)
        from .coords import scale_point
        return scale_point(int(x), int(y), self.client_size(),
                           getattr(self, "reference_size", (1920, 1080)))

    def click(self, x: int, y: int, button: str = "left", hold: float = 0.02) -> None:
        mx, my = self.map_point(x, y)
        self._call("click", mx, my, button, hold)

    def double_click(self, x: int, y: int, button: str = "left", gap: float = 0.06) -> None:
        mx, my = self.map_point(x, y)
        self._call("double_click", mx, my, button, gap)

    def key_press(self, vk: int, hold: float = 0.03) -> None:
        self._call("key_press", vk, hold)

    # ── 自检：发一个动作看画面变没变，用来判断"投递是否真的送到游戏" ──
    def verify_delivery(self, grab, probe_point: tuple[int, int] | None = None,
                        threshold: float = 1.2, settle: float = 0.8) -> tuple[bool, float]:
        """点一下屏幕安全位置，比较前后帧差异。

        Args:
            grab: 无参函数，返回 Frame
            probe_point: 客户区坐标，默认取窗口中心偏上
            threshold: 平均像素差超过这个值就算"有反应"
            settle: 点击后等多久再抓帧

        Returns:
            (是否有效, 画面平均差异)
        """
        import time

        import numpy as np

        f0 = grab()
        if f0 is None:
            return False, 0.0
        # 帧可能带 offset（窗口部分在屏幕外时整屏抓图裁剪）；点击要的是客户区坐标
        off_x, off_y = getattr(f0, "offset", (0, 0))
        px, py = probe_point or (int(off_x) + f0.width // 2, int(off_y) + max(10, f0.height // 3))
        try:
            self.click(px, py)
        except Exception as e:  # noqa: BLE001
            log.debug("verify_delivery 点击失败: %s", e)
            return False, 0.0
        time.sleep(settle)
        f1 = grab()
        if f1 is None or f1.image.shape != f0.image.shape:
            return True, 999.0
        diff = float(np.abs(f1.image.astype(np.int16) - f0.image.astype(np.int16)).mean())
        return diff >= threshold, diff

    def __getattr__(self, item):
        be = self.__dict__.get("_backend")
        if be is None:
            raise AttributeError(item)
        return getattr(be, item)


__all__ = [
    "AUTO_ORDER",
    "BACKEND_NAMES",
    "InputController",
    "ProbeResult",
    "available_backends",
    "create_backend",
    "pick_best",
    "probe_all",
    "probe_backend",
]
