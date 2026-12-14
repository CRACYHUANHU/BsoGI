"""输入后端基类。

输入后端分两级：后端（Backend）拿通道（Channel）。

- **Backend**（本模块）负责"设备级"的事：绑定窗口、准备激活、释放全部按键；
- **Channel** 由 backend 内部持有，负责具体一种投递方式。

对上层只暴露 Backend。三种实现：

- :class:`~.postmessage.PostMessageBackend` — 后台消息投递，不抢焦点
- :class:`~.sendinput.SendInputBackend` — 真 SendInput，需要游戏在前台
- :class:`~.gamepad.GamepadBackend` — 虚拟手柄（ViGEmBus），最像人手

统一能力表见 :class:`Capabilities`，上层据此决定能做什么，不用 isinstance 判断。
"""
from __future__ import annotations

import abc
import threading
import time
from dataclasses import dataclass

from ..win32 import api


class InputError(RuntimeError):
    """输入失败。"""


@dataclass(frozen=True)
class Capabilities:
    background: bool = False  # 能否在窗口不在前台时工作
    click: bool = True  # 鼠标点击
    click_client_coords: bool = True  # 能否精确点击客户区内坐标
    move_relative: bool = False  # 相对移动（转视角）
    move_absolute: bool = False  # 绝对移动
    wheel: bool = False  # 滚轮
    key: bool = True  # 键盘
    gamepad: bool = False  # 手柄轴/扳机
    multi_monitor: bool = True  # 多显示器下坐标是否可靠

    def describe(self) -> str:
        flags = [k for k, v in self.__dict__.items() if v]
        return ", ".join(flags)


class InputBackend(abc.ABC):
    name: str = "base"
    capabilities: Capabilities = Capabilities()

    def __init__(self, hwnd: int, activation: bool = True):
        self.hwnd = hwnd
        self.activation = activation  # 后台后端：投递前是否补发 WM_ACTIVATE
        self._held_keys: set[int] = set()
        self._held_buttons: set[str] = set()
        self._lock = threading.RLock()
        self._closed = False

    # ── 生命周期 ────────────────────────────────────────────────────────
    @classmethod
    def is_available(cls) -> bool:
        return True

    def start(self) -> None:
        """打开后端。"""

    def close(self) -> None:
        """释放资源，幂等。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.release_all()

    def __enter__(self) -> "InputBackend":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── 鼠标 ────────────────────────────────────────────────────────────
    @abc.abstractmethod
    def click(self, x: int, y: int, button: str = "left", hold: float = 0.02) -> None:
        """在客户区坐标 (x, y) 点击一次。"""

    def double_click(self, x: int, y: int, button: str = "left", gap: float = 0.06) -> None:
        self.click(x, y, button, hold=0.015)
        time.sleep(gap)
        self.click(x, y, button, hold=0.015)

    def move_to(self, x: int, y: int) -> None:
        raise InputError(f"{self.name} 不支持绝对移动")

    def move_by(self, dx: int, dy: int) -> None:
        raise InputError(f"{self.name} 不支持相对移动")

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left",
             duration: float = 0.3, steps: int = 12) -> None:
        """从 (x1,y1) 拖到 (x2,y2)，中间分步移动，模拟真人拖动。"""
        self.mouse_down(x1, y1, button)
        try:
            for i in range(1, steps + 1):
                nx = x1 + (x2 - x1) * i // steps
                ny = y1 + (y2 - y1) * i // steps
                self.move_to(nx, ny)
                time.sleep(max(0.001, duration / steps))
        finally:
            self.mouse_up(x2, y2, button)

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        raise InputError(f"{self.name} 不支持独立的按下")

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        raise InputError(f"{self.name} 不支持独立的抬起")

    def scroll(self, clicks: int, x: int | None = None, y: int | None = None) -> None:
        raise InputError(f"{self.name} 不支持滚轮")

    # ── 键盘 ────────────────────────────────────────────────────────────
    @abc.abstractmethod
    def key_press(self, vk: int, hold: float = 0.03) -> None:
        """按下并抬起一个虚拟键。"""

    def key_down(self, vk: int) -> None:
        raise InputError(f"{self.name} 不支持独立按下")

    def key_up(self, vk: int) -> None:
        raise InputError(f"{self.name} 不支持独立抬起")

    def hotkey(self, *vks: int, hold: float = 0.02) -> None:
        """依次按下，倒序抬起，例如 hotkey(VK_ESC, VK_F1)。"""
        pressed: list[int] = []
        try:
            for vk in vks:
                self.key_down(vk)
                self._held_keys.add(vk)
                pressed.append(vk)
                time.sleep(hold)
        finally:
            for vk in reversed(pressed):
                self.key_up(vk)
                self._held_keys.discard(vk)
                time.sleep(hold / 2)

    def type_text(self, text: str) -> None:
        """输入 ASCII 文本（走 VkKeyScan，仅支持可映射的字符）。"""
        for ch in text:
            code = api.user32.VkKeyScanW(ch)
            if code == -1:
                raise InputError(f"字符 {ch!r} 无法映射到虚拟键")
            vk = code & 0xFF
            shift = (code >> 8) & 0xFF
            if shift & 1:
                self.hotkey(0x10, vk)  # Shift
            else:
                self.key_press(vk)

    def release_all(self) -> None:
        """把本后端按下过的键/鼠标键全部抬起，异常退出时调用。"""
        with self._lock:
            for vk in list(self._held_keys):
                try:
                    self.key_up(vk)
                except Exception:  # noqa: BLE001
                    pass
            self._held_keys.clear()
            for btn in list(self._held_buttons):
                try:
                    cx, cy = api.screen_to_client(self.hwnd, *self._current_screen_pos())
                    self.mouse_up(cx, cy, btn)
                except Exception:  # noqa: BLE001
                    pass
            self._held_buttons.clear()

    def _current_screen_pos(self) -> tuple[int, int]:
        import ctypes
        import ctypes.wintypes as wt

        p = wt.POINT()
        api.user32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    # ── 辅助 ────────────────────────────────────────────────────────────
    def is_ready(self) -> bool:
        """窗口是否还在、前端状态是否满足该后端要求。"""
        return bool(api.user32.IsWindow(self.hwnd))

    @property
    def held_keys(self) -> set[int]:
        return set(self._held_keys)


def to_client(hwnd: int, x: int, y: int) -> tuple[int, int]:
    """把客户区坐标转成屏幕坐标（多数后端需要）。"""
    return api.client_to_screen(hwnd, x, y)


__all__ = ["Capabilities", "InputBackend", "InputError", "to_client"]
