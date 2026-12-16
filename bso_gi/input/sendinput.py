"""前台输入：真 SendInput。最通用、最像真人，但要求游戏在前台。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

from ..win32 import api
from ..win32 import defines as D
from .base import Capabilities, InputBackend, InputError


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wt.ULONG)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wt.ULONG)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


INPUT_SIZE = ctypes.sizeof(_INPUT)

# 扩展键：方向键、Home/End/PgUp/PgDn、Insert/Delete、NumLock、右 Ctrl/Alt、Win、PrintScreen 等
_EXTENDED_VKS = {
    0x25, 0x26, 0x27, 0x28,  # ←↑→↓
    0x21, 0x22, 0x23, 0x24,  # PgUp PgDn End Home
    0x2D, 0x2E,  # Insert Delete
    0x90, 0x2C, 0x2C,  # NumLock PrintScreen
    0xA3, 0xA5, 0x5B, 0x5C, 0x5D,  # RCtrl RAlt LWin RWin Apps
    0x6F, 0x2F, 0x2A,  # 小键盘 / *
}

_XBUTTON_FLAGS = {"x1": 0x0001, "x2": 0x0002}


def _send(*inputs: _INPUT) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    n = api.user32.SendInput(len(inputs), ctypes.byref(arr), INPUT_SIZE)
    if n != len(inputs):
        err = ctypes.get_last_error()
        raise InputError(f"SendInput 只投递了 {n}/{len(inputs)} 条：{ctypes.FormatError(err)}")


def abs_from_screen(sx: int, sy: int, virtual_rect: tuple[int, int, int, int]) -> tuple[int, int]:
    """屏幕像素 → SendInput 归一化绝对坐标（0..65535，配合 VIRTUALDESK 覆盖整个虚拟桌面）。

    ``virtual_rect`` = (x, y, w, h)（多显示器时为所有显示器并集，原点可为负）。
    进程须已 Per-Monitor V2 DPI 感知：此时屏幕坐标与虚拟桌面尺寸同为物理像素。
    """
    vx, vy, vw, vh = virtual_rect
    nx = int(round((sx - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((sy - vy) * 65535 / max(1, vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    return _INPUT(
        type=D.INPUT_MOUSE,
        mi=_MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=None),
    )


def _key_input(vk: int, up: bool = False, extended: bool | None = None,
               scancode_mode: bool = False) -> _INPUT:
    """构造一条键盘输入。

    ``scancode_mode`` 为真时用扫描码而不是虚拟键码——见 `SendInputBackend` 的说明。
    """
    if extended is None:
        extended = vk in _EXTENDED_VKS
    flags = 0
    if up:
        flags |= D.KEYEVENTF_KEYUP
    if extended:
        flags |= D.KEYEVENTF_EXTENDEDKEY
    scan = api.user32.MapVirtualKeyW(vk, 0) & 0xFF

    if scancode_mode:
        return _INPUT(
            type=D.INPUT_KEYBOARD,
            ki=_KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags | D.KEYEVENTF_SCANCODE,
                           time=0, dwExtraInfo=None),
        )
    return _INPUT(
        type=D.INPUT_KEYBOARD,
        ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=None),
    )


class SendInputBackend(InputBackend):
    """真 SendInput。最通用的一条路。

    **三种按键模式**（这是本后端最关键的设计，其它地方没有）：

    ``vk``（默认）：填 `wVk`，让系统自己映射到扫描码。
        绝大多数程序（记事本、浏览器、普通 Win32 应用）都认。

    ``scancode``：填 `wScan` + `KEYEVENTF_SCANCODE`，`wVk` 留 0。
        **一些用 DirectInput / RawInput 收输入的游戏只认扫描码**，
        对纯 VK 的消息没反应。遇到"点了没反应但通道确实通了"时先试这个。

    ``both``：两种各发一次。兼容性最好，代价是按键会被处理两次
        （对"按一下切页签"这种会切两下，慎用）。

    切换方式：``SendInputBackend(hwnd, key_mode="scancode")``，
    或在 `configs/app.yaml` 里写 ``input.key_mode: scancode``。
    """

    name = "sendinput"
    capabilities = Capabilities(
        background=False,
        click=True,
        click_client_coords=True,
        move_relative=True,
        move_absolute=True,
        wheel=True,
        key=True,
        gamepad=False,
        multi_monitor=True,
    )

    KEY_MODES = ("vk", "scancode", "both")

    def __init__(self, hwnd: int, require_foreground: bool = True, settle: float = 0.02,
                 key_mode: str = "vk"):
        super().__init__(hwnd, activation=False)
        self.require_foreground = require_foreground
        self.settle = settle
        self.key_mode = key_mode if key_mode in self.KEY_MODES else "vk"

    # ── 内部 ────────────────────────────────────────────────────────────
    def _check_focus(self) -> None:
        if not self.require_foreground or api.is_foreground(self.hwnd):
            return
        if not api.user32.IsWindow(self.hwnd):
            raise InputError(f"目标窗口 0x{int(self.hwnd):X} 已不存在，SendInput 无法投递")
        # 前台被抢走时先自己拉回来再判断，拉不回来才报错
        try:
            api.try_set_foreground(self.hwnd)
            import time as _t
            _t.sleep(0.15)
        except Exception:  # noqa: BLE001
            pass
        if not api.is_foreground(self.hwnd):
            if not api.user32.IsWindow(self.hwnd):
                raise InputError(f"目标窗口 0x{int(self.hwnd):X} 已不存在，SendInput 无法投递")
            raise InputError("游戏不在前台，SendInput 会被投递到别的窗口（先 focus_window()）")

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        x = api.user32.GetSystemMetrics(D.SM_XVIRTUALSCREEN)
        y = api.user32.GetSystemMetrics(D.SM_YVIRTUALSCREEN)
        w = api.user32.GetSystemMetrics(D.SM_CXVIRTUALSCREEN)
        h = api.user32.GetSystemMetrics(D.SM_CYVIRTUALSCREEN)
        return x, y, w, h

    def _abs_from_screen(self, sx: int, sy: int) -> tuple[int, int]:
        return abs_from_screen(sx, sy, self._virtual_screen())

    # ── 鼠标 ────────────────────────────────────────────────────────────
    def move_to(self, x: int, y: int) -> None:
        """客户区坐标 -> 屏幕绝对坐标 -> SendInput 绝对移动。"""
        self._check_focus()
        sx, sy = api.client_to_screen(self.hwnd, x, y)
        nx, ny = self._abs_from_screen(sx, sy)
        _send(_mouse_input(D.MOUSEEVENTF_MOVE | D.MOUSEEVENTF_ABSOLUTE | D.MOUSEEVENTF_VIRTUALDESK, nx, ny))

    def move_by(self, dx: int, dy: int) -> None:
        """相对移动：游戏里转视角用这个。

        两种实现，按"是否有光标的绝对坐标"降级：
        1. 读当前光标位置 → 加偏移 → 用绝对坐标投递（最稳，多显示器也对）
        2. 光标读不到时，回退成 `MOUSEEVENTF_MOVE` 的相对增量
        """
        self._check_focus()
        p = wt.POINT()
        if api.user32.GetCursorPos(ctypes.byref(p)):
            nx, ny = self._abs_from_screen(p.x + int(dx), p.y + int(dy))
            _send(_mouse_input(D.MOUSEEVENTF_MOVE | D.MOUSEEVENTF_ABSOLUTE
                               | D.MOUSEEVENTF_VIRTUALDESK, nx, ny))
            return
        _send(_mouse_input(D.MOUSEEVENTF_MOVE, int(dx), int(dy)))

    def _button_flags(self, button: str, down: bool) -> tuple[int, int]:
        button = button.lower()
        table = {
            "left": (D.MOUSEEVENTF_LEFTDOWN, D.MOUSEEVENTF_LEFTUP),
            "right": (D.MOUSEEVENTF_RIGHTDOWN, D.MOUSEEVENTF_RIGHTUP),
            "middle": (D.MOUSEEVENTF_MIDDLEDOWN, D.MOUSEEVENTF_MIDDLEUP),
        }
        if button in table:
            return table[button][0 if down else 1], 0
        if button in _XBUTTON_FLAGS:
            return (D.MOUSEEVENTF_XDOWN if down else D.MOUSEEVENTF_XUP), _XBUTTON_FLAGS[button]
        raise InputError(f"未知鼠标键 {button}")

    def click(self, x: int, y: int, button: str = "left", hold: float = 0.02) -> None:
        self._check_focus()
        self.move_to(x, y)
        time.sleep(self.settle)
        down_flag, data = self._button_flags(button, True)
        up_flag, _ = self._button_flags(button, False)
        with self._lock:
            _send(_mouse_input(down_flag, data=data))
            if hold > 0:
                time.sleep(hold)
            _send(_mouse_input(up_flag, data=data))

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        self._check_focus()
        self.move_to(x, y)
        down_flag, data = self._button_flags(button, True)
        _send(_mouse_input(down_flag, data=data))
        self._held_buttons.add(button.lower())

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        up_flag, data = self._button_flags(button, False)
        try:
            self.move_to(x, y)
        except InputError:
            pass
        _send(_mouse_input(up_flag, data=data))
        self._held_buttons.discard(button.lower())

    def scroll(self, clicks: int, x: int | None = None, y: int | None = None) -> None:
        """clicks > 0 向上滚，< 0 向下滚。"""
        self._check_focus()
        if x is not None and y is not None:
            self.move_to(x, y)
            time.sleep(self.settle)
        _send(_mouse_input(D.MOUSEEVENTF_WHEEL, data=clicks * 120))

    # ── 键盘 ────────────────────────────────────────────────────────────
    def _key_inputs(self, vk: int, up: bool) -> list[_INPUT]:
        """按 key_mode 决定发哪一种（或两种）键盘输入。"""
        if self.key_mode == "scancode":
            return [_key_input(vk, up=up, scancode_mode=True)]
        if self.key_mode == "both":
            return [_key_input(vk, up=up, scancode_mode=False),
                    _key_input(vk, up=up, scancode_mode=True)]
        return [_key_input(vk, up=up, scancode_mode=False)]

    def key_down(self, vk: int) -> None:
        self._check_focus()
        _send(*self._key_inputs(vk, up=False))
        self._held_keys.add(vk)

    def key_up(self, vk: int) -> None:
        try:
            self._check_focus()
        except InputError:
            pass
        _send(*self._key_inputs(vk, up=True))
        self._held_keys.discard(vk)

    def key_press(self, vk: int, hold: float = 0.03) -> None:
        self._check_focus()
        _send(*self._key_inputs(vk, up=False))
        time.sleep(hold)
        _send(*self._key_inputs(vk, up=True))
