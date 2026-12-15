"""后台输入：PostMessage 投递鼠标/键盘消息，不移动真实光标、不抢焦点。

- 鼠标：WM_MOUSEMOVE → WM_LBUTTONDOWN（wParam=MK_LBUTTON，lParam=MAKELPARAM(x,y)）
  → 短 sleep（hold）→ WM_LBUTTONUP；客户区坐标。消息发给客户区 (x,y) 处最深的
  可见子窗口（没有子窗口就是顶层窗口；``child_target=False`` 强制顶层）。
- 键盘：WM_KEYDOWN / WM_KEYUP；lParam repeat=1、scan=MapVirtualKey(vk,0)<<16、
  扩展键 bit24、首次按下 bit30=0、抬起 bit30=1 + bit31=1。
- 激活：窗口不在前台时先投递 WM_ACTIVATEAPP / WM_ACTIVATE(WA_ACTIVE) / WM_SETFOCUS
  （只是消息，不调用 SetForegroundWindow、不抢真实焦点；``activation=False`` 关掉）。

本游戏是否认窗口消息取决于游戏本身：默认后端见 configs/app.yaml（当前 sendinput），
postmessage 为可选后端；相对移动、滚轮在多数 Unity 游戏不生效，如实标记不支持。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

from ..win32 import api
from ..win32 import defines as D
from .base import Capabilities, InputBackend, InputError


def _key_lparam(vk: int, up: bool) -> int:
    """WM_KEYDOWN/WM_KEYUP 的 lParam。

    布局（低→高）：
      bit0-15  repeat count (=1)
      bit16-23 scan code
      bit24    extended key 标志
      bit29    上下文码（Alt 按住时为 1）
      bit30    前一键状态（首次按下必须是 0；重复/抬起为 1）
      bit31    转换状态（=1 表示正在释放）

    之前 keydown 把 bit30 固定写成 1（等于“重复按键”），部分 Unity 输入处理会忽略/误判；
    首次 keydown 按标准写 0，keyup 写 bit30+bit31。
    """
    scan = api.user32.MapVirtualKeyW(vk, 0) & 0xFF
    lp = 1 | (scan << 16)
    if vk in _EXTENDED_VKS:
        lp |= 1 << 24
    if up:
        lp |= (1 << 30) | (1 << 31)
    return lp


# 与 SendInput 后端保持同一份扩展键表
_EXTENDED_VKS = {
    0x25, 0x26, 0x27, 0x28,
    0x21, 0x22, 0x23, 0x24,
    0x2D, 0x2E,
    0x90, 0x2C,
    0xA3, 0xA5, 0x5B, 0x5C, 0x5D,
    0x6F, 0x2F, 0x2A,
}

_BUTTON_DOWN_MSG = {
    "left": (D.WM_LBUTTONDOWN, D.MK_LBUTTON),
    "right": (D.WM_RBUTTONDOWN, D.MK_RBUTTON),
    "middle": (D.WM_MBUTTONDOWN, D.MK_MBUTTON),
}
_BUTTON_UP_MSG = {
    "left": D.WM_LBUTTONUP,
    "right": D.WM_RBUTTONUP,
    "middle": D.WM_MBUTTONUP,
}

# WM_MOUSEWHEEL 的坐标是**屏幕坐标**（不是客户区），
# 这是 Win32 里少有的例外，打包 lParam 时必须先 ClientToScreen。
WHEEL_DELTA = 120

# ChildWindowFromPointEx 的跳过标志：不可见 / 禁用的子窗口不参与命中测试
_CWP_SKIP = 0x0001 | 0x0002  # CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
try:  # 设好 argtypes，64 位下 POINT 按值传，不设会传错
    api.user32.ChildWindowFromPointEx.argtypes = [wt.HWND, wt.POINT, wt.UINT]
    api.user32.ChildWindowFromPointEx.restype = wt.HWND
except AttributeError:  # pragma: no cover
    pass


class PostMessageBackend(InputBackend):
    name = "postmessage"
    capabilities = Capabilities(
        background=True,
        click=True,
        click_client_coords=True,
        move_relative=False,   # 见 scroll()/move_by() 的说明
        move_absolute=False,   # 只是记录坐标，不动真实光标
        wheel=True,            # 投递 WM_MOUSEWHEEL，游戏认不认看实现
        key=True,
        gamepad=False,
        multi_monitor=True,
    )

    def __init__(self, hwnd: int, activation: bool = True, click_settle: float = 0.04,
                 child_target: bool = True):
        super().__init__(hwnd, activation=activation)
        # 未调用过 move_to 时的默认点位（16,16）
        self._pointer: tuple[int, int] = (16, 16)
        self.click_settle = click_settle
        # 鼠标消息发给客户区 (x,y) 下最深的子窗口（没有子窗口就是顶层窗口）。
        # Electron/Chromium 这类启动器真正处理鼠标的是子窗口；Unity 游戏一般没有子窗口。
        self.child_target = bool(child_target)

    # ── 内部 ────────────────────────────────────────────────────────────
    def _prepare(self) -> None:
        """窗口不在前台时先投递 WM_ACTIVATEAPP / WM_ACTIVATE / WM_SETFOCUS（不抢真实焦点）。"""
        if not self.activation:
            return
        if api.user32.GetForegroundWindow() != self.hwnd:
            u = api.user32
            u.PostMessageW(self.hwnd, 0x001C, 1, 0)                 # WM_ACTIVATEAPP（激活）
            u.PostMessageW(self.hwnd, D.WM_ACTIVATE, 1, self.hwnd)  # WA_ACTIVE + 被激活窗口
            u.PostMessageW(self.hwnd, D.WM_SETFOCUS, 0, 0)          # 焦点给本窗口

    def _post(self, msg: int, wparam: int, lparam: int, *, hwnd: int | None = None) -> None:
        target = self.hwnd if hwnd is None else hwnd
        if not api.user32.PostMessageW(target, msg, wparam, lparam):
            err = ctypes.get_last_error()
            raise InputError(
                f"PostMessage 失败 msg=0x{msg:04X} hwnd=0x{target:X} err={err}"
                f"（{ctypes.FormatError(err).strip() if err else '未知'}；"
                "权限不足 / 窗口无效时会被系统拒绝）")

    def _mouse_target(self, x: int, y: int) -> int:
        """客户区 (x, y) 处负责接收鼠标消息的窗口：最深的可见子窗口，没有就是顶层窗口。"""
        if not self.child_target:
            return self.hwnd
        cur = self.hwnd
        cx, cy = int(x), int(y)
        for _ in range(8):
            try:
                child = api.user32.ChildWindowFromPointEx(cur, wt.POINT(cx, cy), _CWP_SKIP)
            except Exception:  # noqa: BLE001
                break
            if not child or child == cur:
                break
            try:
                sx, sy = api.client_to_screen(cur, cx, cy)
                cx, cy = api.screen_to_client(child, sx, sy)
            except Exception:  # noqa: BLE001
                break
            cur = child
        return cur

    def _lparam(self, x: int, y: int) -> int:
        return D_MAKELPARAM(x, y)

    # ── 鼠标 ────────────────────────────────────────────────────────────
    def move_to(self, x: int, y: int) -> None:
        """只记录坐标，不移动真实光标。"""
        self._pointer = (int(x), int(y))
        self._prepare()
        self._post(D.WM_MOUSEMOVE, 0, self._lparam(x, y))

    def click(self, x: int, y: int, button: str = "left", hold: float = 0.02) -> None:
        """标准点击序列：WM_MOUSEMOVE → WM_LBUTTONDOWN(MK_LBUTTON) → 短 sleep → WM_LBUTTONUP。

        坐标是客户区像素；发给 (x, y) 处最深的可见子窗口（没有子窗口就是顶层窗口）。
        不移动真实光标、不抢焦点。
        """
        button = button.lower()
        if button not in _BUTTON_DOWN_MSG:
            raise InputError(f"后台模式不支持鼠标键 {button}")
        down_msg, mk = _BUTTON_DOWN_MSG[button]
        up_msg = _BUTTON_UP_MSG[button]
        with self._lock:
            self._prepare()
            target = self._mouse_target(x, y)
            lp = self._lparam(x, y)
            self._post(D.WM_MOUSEMOVE, 0, lp, hwnd=target)
            self._post(down_msg, mk, lp, hwnd=target)
            if hold > 0:
                time.sleep(hold)
            self._post(up_msg, 0, lp, hwnd=target)
            self._pointer = (int(x), int(y))
        time.sleep(self.click_settle)

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        button = button.lower()
        if button not in _BUTTON_DOWN_MSG:
            raise InputError(f"后台模式不支持鼠标键 {button}")
        down_msg, mk = _BUTTON_DOWN_MSG[button]
        with self._lock:
            self._prepare()
            target = self._mouse_target(x, y)
            lp = self._lparam(x, y)
            self._post(D.WM_MOUSEMOVE, 0, lp, hwnd=target)
            self._post(down_msg, mk, lp, hwnd=target)
            self._held_buttons.add(button)
            self._pointer = (int(x), int(y))

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        button = button.lower()
        up_msg = _BUTTON_UP_MSG.get(button)
        if up_msg is None:
            raise InputError(f"后台模式不支持鼠标键 {button}")
        with self._lock:
            self._prepare()
            target = self._mouse_target(x, y)
            self._post(up_msg, 0, self._lparam(x, y), hwnd=target)
            self._held_buttons.discard(button)
            self._pointer = (int(x), int(y))

    # ── 滚轮 ────────────────────────────────────────────────────────────
    def scroll(self, clicks: int, x: int | None = None, y: int | None = None) -> None:
        """投递 WM_MOUSEWHEEL。

        clicks > 0 向上滚，< 0 向下滚，每格 120。

        **坑**：WM_MOUSEWHEEL 的 lParam 是**屏幕坐标**，而 WM_MOUSEMOVE 是客户区坐标。
        直接塞客户区坐标会让滚轮跑到窗口外面去，所以这里要 ClientToScreen。
        """
        with self._lock:
            self._prepare()
            cx, cy = (x, y) if (x is not None and y is not None) else self._pointer
            sx, sy = api.client_to_screen(self.hwnd, cx, cy)
            wparam = D_MAKEWPARAM(clicks * WHEEL_DELTA, 0)
            self._post(D.WM_MOUSEWHEEL, wparam, D_MAKELPARAM(sx, sy))

    def move_by(self, dx: int, dy: int) -> None:
        """后台"相对移动"：投递相对偏移的 WM_MOUSEMOVE。

        说明：多数 Unity 游戏用 RawInput 收鼠标，**不会**读这个消息，
        所以转视角基本无效。这里实现是为了兼容那些真的读相对位移的程序
        （某些自研 UI、浏览器内核）。
        """
        with self._lock:
            self._prepare()
            lp = ((dy & 0xFFFF) << 16) | (dx & 0xFFFF)
            self._post(D.WM_MOUSEMOVE, 0, lp)

    # ── 键盘 ────────────────────────────────────────────────────────────
    def key_down(self, vk: int) -> None:
        with self._lock:
            self._prepare()
            self._post(D.WM_KEYDOWN, vk, _key_lparam(vk, up=False))
            self._held_keys.add(vk)

    def key_up(self, vk: int) -> None:
        with self._lock:
            self._prepare()
            self._post(D.WM_KEYUP, vk, _key_lparam(vk, up=True))
            self._held_keys.discard(vk)

    def key_press(self, vk: int, hold: float = 0.03) -> None:
        self.key_down(vk)
        time.sleep(hold)
        self.key_up(vk)


def D_MAKELPARAM(x: int, y: int) -> int:
    """WM_MOUSE* 的 lParam：低 16 位 X，高 16 位 Y（客户区坐标）。"""
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def D_MAKEWPARAM(lo: int, hi: int) -> int:
    """WM_MOUSEWHEEL 的 wParam：低 16 位是滚动量（有符号），高 16 位是键状态。"""
    return ((hi & 0xFFFF) << 16) | (lo & 0xFFFF)


__all__ = ["PostMessageBackend"]
