"""虚拟手柄（ViGEmBus）：最不容易被判定为脚本的一条输入路径。

多数游戏对手柄输入走的是 XInput 轮询，和键鼠的原始输入路径不同；
对于 Unity + 反作弊的组合，手柄往往是最"干净"的操作方式。

依赖：``vgamepad``（需要先装 ViGEmBus 驱动）。未安装时 is_available() 返回 False，
上层会自动跳过，不影响其它后端。
"""
from __future__ import annotations

import time

from ..win32 import api
from .base import Capabilities, InputBackend, InputError

try:  # 可选依赖
    import vgamepad as vg  # type: ignore
except Exception:  # noqa: BLE001  # pragma: no cover
    vg = None


class GamepadBackend(InputBackend):
    """手柄后端。

    "客户区坐标"在这里没有意义——手柄只有摇杆和无量纲坐标。
    所以 click() 被实现成「右摇杆微动 + A 键」，用来模拟"点一下屏幕中央的东西"；
    真正需要精确点击的界面，请用键鼠后端。
    """

    name = "gamepad"
    capabilities = Capabilities(
        background=True,
        click=False,
        click_client_coords=False,
        move_relative=True,
        move_absolute=False,
        wheel=False,
        key=True,
        gamepad=True,
        multi_monitor=True,
    )

    # Unity 游戏常用手柄键值
    PAD_A = 0x1000
    PAD_B = 0x2000
    PAD_X = 0x4000
    PAD_Y = 0x8000

    def __init__(self, hwnd: int = 0, activation: bool = False):
        super().__init__(hwnd, activation=activation)
        self._pad = None

    @classmethod
    def is_available(cls) -> bool:
        if vg is None:
            return False
        try:
            # 能创建才算可用（驱动没装会抛异常）
            p = vg.VX360Gamepad()
            p.reset()
            p.update()
            return True
        except Exception:  # noqa: BLE001
            return False

    def start(self) -> None:
        if vg is None:
            raise InputError("vgamepad 未安装")
        self._pad = vg.VX360Gamepad()

    def close(self) -> None:
        if self._pad is not None:
            try:
                self._pad.reset()
                self._pad.update()
            except Exception:  # noqa: BLE001
                pass
            self._pad = None
        self._closed = True

    # ── 摇杆 / 扳机 ─────────────────────────────────────────────────────
    def right_stick(self, x: float, y: float) -> None:
        """右摇杆：x/y ∈ [-1, 1]，用来转视角。"""
        if self._pad is None:
            raise InputError("手柄后端未 start()")
        self._pad.right_joystick_float(x_value_float=max(-1.0, min(1.0, x)),
                                       y_value_float=max(-1.0, min(1.0, y)))
        self._pad.update()

    def left_stick(self, x: float, y: float) -> None:
        if self._pad is None:
            raise InputError("手柄后端未 start()")
        self._pad.left_joystick_float(x_value_float=max(-1.0, min(1.0, x)),
                                      y_value_float=max(-1.0, min(1.0, y)))
        self._pad.update()

    def trigger(self, left: float | None = None, right: float | None = None) -> None:
        if self._pad is None:
            raise InputError("手柄后端未 start()")
        if left is not None:
            self._pad.left_trigger_float(value_float=max(0.0, min(1.0, left)))
        if right is not None:
            self._pad.right_trigger_float(value_float=max(0.0, min(1.0, right)))
        self._pad.update()

    # ── 鼠标接口映射到扳机 ──────────────────────────────────────────────
    def scroll(self, clicks: int, x: int | None = None, y: int | None = None) -> None:
        """没有滚轮，用右扳机代替（轻推=一格）。"""
        amount = min(1.0, abs(clicks) / 5.0) if clicks else 0.0
        self.trigger(right=amount)
        time.sleep(0.08)
        self.trigger(right=0.0)

    def move_by(self, dx: int, dy: int) -> None:
        """相对移动 = 推右摇杆，游戏里的"转视角"就是这个。"""
        # 把像素量换成摇杆量：约 400px 对应满舵
        rx = max(-1.0, min(1.0, dx / 400.0))
        ry = max(-1.0, min(1.0, dy / 400.0))
        self.right_stick(rx, ry)

    # ── 按键 ────────────────────────────────────────────────────────────
    def press_button(self, button: str, hold: float = 0.05) -> None:
        """button: A/B/X/Y/LB/RB/BACK/START/LS/RS/UP/DOWN/LEFT/RIGHT。"""
        if self._pad is None:
            raise InputError("手柄后端未 start()")
        mapping = {
            "A": vg.XUSB_BUTTON.XUSB_GAMEPAD_A,
            "B": vg.XUSB_BUTTON.XUSB_GAMEPAD_B,
            "X": vg.XUSB_BUTTON.XUSB_GAMEPAD_X,
            "Y": vg.XUSB_BUTTON.XUSB_GAMEPAD_Y,
            "LB": vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER,
            "RB": vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER,
            "BACK": vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK,
            "START": vg.XUSB_BUTTON.XUSB_GAMEPAD_START,
            "LS": vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_THUMB,
            "RS": vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_THUMB,
            "UP": vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP,
            "DOWN": vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN,
            "LEFT": vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_LEFT,
            "RIGHT": vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_RIGHT,
        }
        btn = mapping.get(button.upper())
        if btn is None:
            raise InputError(f"未知手柄键 {button}")
        self._pad.press_button(btn)
        self._pad.update()
        time.sleep(hold)
        self._pad.release_button(btn)
        self._pad.update()

    # ── InputBackend 接口适配 ───────────────────────────────────────────
    def click(self, x: int, y: int, button: str = "left", hold: float = 0.02) -> None:
        """手柄没有坐标点击，退化成按 A。"""
        self.press_button("A", hold=max(hold, 0.05))

    def key_press(self, vk: int, hold: float = 0.03) -> None:
        """把 Unity 手柄虚拟键映射到 A/B/X/Y；其它按键走不了手柄，报错让上层换后端。"""
        pad_map = {self.PAD_A: "A", self.PAD_B: "B", self.PAD_X: "X", self.PAD_Y: "Y"}
        if vk in pad_map:
            self.press_button(pad_map[vk], hold=hold)
            return
        raise InputError(f"手柄后端不支持键盘码 0x{vk:X}")
